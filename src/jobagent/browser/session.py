"""The user's own logged-in browser, driven by Playwright (tech-design 09 §2).

Two modes, chosen by the session spec:
- dedicated profile (default): a Chrome profile under data/users/<id>/browser-profile; you sign in once by hand.
- attach (`cdp_url`): your everyday Chrome started with --remote-debugging-port; the agent opens its own tab
  and never closes your browser.

The agent never types a password. Every navigation goes through the guards: stop file, pacing, then a page
state check that raises `BrowserBlocked` (with a screenshot and HTML snapshot) on a login wall,
checkpoint, CAPTCHA or rate-limit page.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from jobagent.browser.guards import BrowserBlocked, Detection, KillSwitch, Pacer, PageState, detect, is_member_page
from jobagent.config import BrowserSettings, ConfigError
from jobagent.core.interfaces import BrowserSessionSpec

if TYPE_CHECKING:
    from playwright.sync_api import Locator, Page, Response

LINKEDIN = "https://www.linkedin.com"
FEED_URL = LINKEDIN + "/feed/"
LOGIN_URL = LINKEDIN + "/login"


def cdp_by_ip(url: str) -> str:
    """Chrome answers its debug port only for `localhost` or an IP in the Host header, so a name such as
    `host.docker.internal` (tech-design 18 §4.1) is resolved to its IP first."""
    import ipaddress
    import socket
    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit(url)
    host = parts.hostname or ""
    try:
        ipaddress.ip_address(host)
        return url
    except ValueError:
        pass
    if host in ("", "localhost"):
        return url
    try:
        ip = socket.gethostbyname(host)
    except OSError:
        return url  # let the connect fail with the usual hint
    netloc = ip + (f":{parts.port}" if parts.port else "")
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


@dataclass(frozen=True)
class LoginStatus:
    logged_in: bool
    detection: Detection
    url: str
    evidence: tuple[Path, ...] = ()

    def describe(self) -> str:
        if self.logged_in:
            return "signed in to LinkedIn"
        if self.detection.ok:
            return f"not signed in ({self.detection.reason or 'landed on ' + self.url})"
        return f"{self.detection.state.value.replace('_', ' ')}: {self.detection.reason}"


class BrowserSession:
    """One open page in the user's browser, with guarded actions."""

    def __init__(
        self,
        page: Page,
        *,
        pacer: Pacer,
        kill: KillSwitch,
        evidence_dir: Path,
        timeout_s: float = 30.0,
        base_url: str = LINKEDIN,
        cooldown_root: Path | None = None,
    ):
        self.cooldown_root = cooldown_root  # where a LinkedIn rate limit is recorded (browser/cooldown.py)
        self.page = page
        self.pacer = pacer
        self.kill = kill
        self.evidence_dir = evidence_dir
        self.timeout_ms = timeout_s * 1000
        self.base_url = base_url.rstrip("/")  # tests point this at a local fake site

    # ------------------------------------------------------------ opening

    @classmethod
    @contextmanager
    def open(
        cls,
        spec: BrowserSessionSpec,
        settings: BrowserSettings,
        *,
        pacer: Pacer,
        kill: KillSwitch,
        evidence_dir: Path,
        cooldown_root: Path | None = None,
    ) -> Iterator[BrowserSession]:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            if spec.cdp_url:
                try:
                    browser = pw.chromium.connect_over_cdp(cdp_by_ip(spec.cdp_url))
                except PlaywrightError as exc:
                    raise ConfigError(
                        f"Could not attach to Chrome at {spec.cdp_url}. Start Chrome with "
                        f"--remote-debugging-port and a non-default --user-data-dir, or remove [browser] cdp_url."
                    ) from exc
                context = browser.contexts[0] if browser.contexts else browser.new_context()
                page = context.new_page()  # our own tab; the user's tabs are left alone
                try:
                    yield cls(
                        page,
                        pacer=pacer,
                        kill=kill,
                        evidence_dir=evidence_dir,
                        timeout_s=settings.navigation_timeout_s,
                        cooldown_root=cooldown_root,
                    )
                finally:
                    _quietly(page.close)  # disconnects on exit; the user's Chrome keeps running
                return

            if spec.profile_dir is None:
                raise ConfigError("Browser session has neither a cdp_url nor a profile directory.")
            spec.profile_dir.mkdir(parents=True, exist_ok=True)
            try:
                context = pw.chromium.launch_persistent_context(
                    str(spec.profile_dir),
                    channel=settings.channel or None,
                    headless=settings.headless,
                    no_viewport=True,  # use the real window size, like a person would
                )
            except PlaywrightError as exc:
                raise ConfigError(_launch_hint(exc, settings, spec.profile_dir)) from exc
            try:
                page = context.pages[0] if context.pages else context.new_page()
                yield cls(
                    page,
                    pacer=pacer,
                    kill=kill,
                    evidence_dir=evidence_dir,
                    timeout_s=settings.navigation_timeout_s,
                    cooldown_root=cooldown_root,
                )
            finally:
                _quietly(context.close)

    # ------------------------------------------------------------ guarded actions

    def goto(self, url: str) -> Detection:
        """Navigate after the stop check and a human pause; raise BrowserBlocked on any blocking page."""
        self.kill.check()
        self.pacer.wait()
        response = self.page.goto(url, wait_until="domcontentloaded", timeout=self.timeout_ms)
        detection = self.state(response)
        if not detection.ok:
            self._blocked(detection)
        return detection

    def _blocked(self, detection: Detection) -> None:
        if detection.state is PageState.RATE_LIMITED and self.cooldown_root is not None:
            from jobagent.browser import cooldown

            with contextlib.suppress(OSError):
                cooldown.start(self.cooldown_root, detection.reason)
        raise BrowserBlocked(detection, self.page.url, self.capture(detection.state.value))

    def click(self, locator: Locator) -> Detection:
        """Click after the stop check and a human pause; raise BrowserBlocked if a blocking page appears."""
        self.kill.check()
        self.pacer.wait()
        locator.click(timeout=self.timeout_ms)
        self.page.wait_for_timeout(1000)
        detection = self.state()
        if not detection.ok:
            self._blocked(detection)
        return detection

    def state(self, response: Response | None = None) -> Detection:
        status = response.status if response is not None else None
        return detect(self.page.url, self._html(), self._text(), status)

    def capture(self, label: str) -> list[Path]:
        """Screenshot + HTML of the current page as evidence (tech-design 09 §7)."""
        self.evidence_dir.mkdir(parents=True, exist_ok=True)
        stem = self.evidence_dir / f"{label}-{datetime.now(UTC).strftime('%Y%m%dT%H%M%S%f')}"
        saved: list[Path] = []
        try:
            self.page.screenshot(path=str(stem.with_suffix(".png")), full_page=True)
            saved.append(stem.with_suffix(".png"))
        except Exception:  # noqa: BLE001  evidence is best effort; never mask the real problem
            pass
        html = self._html()
        if html:
            stem.with_suffix(".html").write_text(html, encoding="utf-8")
            saved.append(stem.with_suffix(".html"))
        return saved

    # ------------------------------------------------------------ login

    def login_status(self) -> LoginStatus:
        """Open the feed (read-only) and report whether this browser is signed in."""
        try:
            detection = self.goto(self.base_url + "/feed/")
        except BrowserBlocked as blocked:
            return LoginStatus(False, blocked.detection, blocked.url, tuple(blocked.evidence))
        url = self.page.url
        return LoginStatus(is_member_page(url), detection, url)

    def wait_for_login(
        self,
        timeout_s: float,
        *,
        poll_s: float = 2.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> LoginStatus:
        """Watch (never touch) the page while the user signs in by hand, including any 2-step check."""
        deadline = clock() + timeout_s
        while True:
            self.kill.check()
            if self.page.is_closed():
                return LoginStatus(False, Detection(PageState.OK, "browser window closed"), "")
            url = self.page.url
            detection = self.state()
            if detection.ok and is_member_page(url):
                return LoginStatus(True, detection, url)
            if clock() >= deadline:
                return LoginStatus(False, detection, url)
            sleep(poll_s)

    def open_login_page(self) -> None:
        """Show LinkedIn's sign-in page for the user. A login wall here is expected, so it is not an error."""
        self.kill.check()
        self.pacer.wait()
        self.page.goto(self.base_url + "/login", wait_until="domcontentloaded", timeout=self.timeout_ms)

    # ------------------------------------------------------------ helpers

    def _html(self) -> str:
        try:
            return self.page.content()
        except Exception:  # noqa: BLE001  page mid-navigation or closed
            return ""

    def _text(self) -> str:
        try:
            return self.page.inner_text("body", timeout=2000)
        except Exception:  # noqa: BLE001
            return ""


def _quietly(fn: Callable[[], object]) -> None:
    with contextlib.suppress(Exception):  # closing a browser the user already closed
        fn()


def _launch_hint(exc: Exception, settings: BrowserSettings, profile_dir: Path) -> str:
    msg = str(exc).splitlines()[0]
    if "Executable doesn't exist" in str(exc) or "is not found" in str(exc) or "distribution" in str(exc):
        return (
            f"Could not start browser channel {settings.channel!r} ({msg}). Install Google Chrome, set "
            f'[browser] channel = "msedge", or remove channel and run `.venv\\Scripts\\playwright install chromium`.'
        )
    return (
        f"Could not start the browser ({msg}). If a window from an earlier run is still open on "
        f"{profile_dir}, close it and try again."
    )


@contextmanager
def open_session(ctx, provider, *, label: str = "session") -> Iterator[BrowserSession]:
    """Open this user's browser with the guards from their settings. `ctx` is a UserContext."""
    run = ctx.app.run
    settings = ctx.app.browser
    spec = provider.session_for(ctx.user_id)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    with BrowserSession.open(
        spec,
        settings,
        pacer=Pacer(run.min_action_delay_s, run.max_action_delay_s),
        kill=KillSwitch(ctx.paths.stop_file),
        evidence_dir=ctx.paths.screenshots / f"{label}-{stamp}",
        cooldown_root=ctx.paths.root,
    ) as session:
        yield session


__all__ = [
    "FEED_URL",
    "LOGIN_URL",
    "BrowserBlocked",
    "BrowserSession",
    "LoginStatus",
    "PageState",
    "open_session",
]
