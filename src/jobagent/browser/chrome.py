"""Job Agent Chrome from the web UI: is it reachable, open a LinkedIn page in it, fill a LinkedIn edit form
(docs/workflow/15-settings-and-linkedin.md).

Pages open as a new tab in Job Agent Chrome (the Chrome with your LinkedIn sign-in) and stay open for you. Only
https://www.linkedin.com pages can be opened. Filling a form never clicks Save: you check it and save it yourself.
"""

from __future__ import annotations

import contextlib
import json
import random
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

from jobagent.browser.session import cdp_by_ip

LINKEDIN_HOSTS = {"www.linkedin.com", "linkedin.com"}


class ChromeError(RuntimeError):
    pass


def _cdp(cdp_url: str | None) -> str:
    if not cdp_url:
        raise ChromeError("No Job Agent Chrome address is set ([browser] cdp_url or JOBAGENT_CDP_URL).")
    return cdp_by_ip(cdp_url).rstrip("/")


def status(cdp_url: str | None, timeout: float = 3) -> dict[str, object]:
    """{'ok': bool, 'browser': 'Chrome/…', 'tabs': n, 'linkedin_tabs': n, 'error': str|None}"""
    try:
        base = _cdp(cdp_url)
        with urllib.request.urlopen(base + "/json/version", timeout=timeout) as r:
            version = json.loads(r.read())
        with urllib.request.urlopen(base + "/json/list", timeout=timeout) as r:
            tabs = [t for t in json.loads(r.read()) if t.get("type") == "page"]
    except (ChromeError, OSError, ValueError) as exc:
        return {"ok": False, "browser": None, "tabs": 0, "linkedin_tabs": 0, "error": _why(exc)}
    linkedin = [t for t in tabs if urllib.parse.urlsplit(t.get("url", "")).hostname in LINKEDIN_HOSTS]
    return {
        "ok": True,
        "browser": version.get("Browser"),
        "tabs": len(tabs),
        "linkedin_tabs": len(linkedin),
        "error": None,
    }


def _why(exc: Exception) -> str:
    if isinstance(exc, ChromeError):
        return str(exc)
    return (
        "Job Agent Chrome isn't reachable. Open it from the “Job Agent Chrome” shortcut on your "
        "desktop and keep it open."
    )


def check_linkedin_url(url: str) -> str:
    parts = urllib.parse.urlsplit(url.strip())
    if parts.scheme != "https" or parts.hostname not in LINKEDIN_HOSTS:
        raise ChromeError("Only https://www.linkedin.com pages can be opened in Job Agent Chrome.")
    return urllib.parse.urlunsplit(parts)


def open_tab(cdp_url: str | None, url: str, timeout: float = 5) -> str:
    """Open url in a new Job Agent Chrome tab and bring it to the front. Returns the tab's id."""
    url = check_linkedin_url(url)
    base = _cdp(cdp_url)
    req = urllib.request.Request(base + "/json/new?" + urllib.parse.quote(url, safe=":/?=&%#"), method="PUT")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            tab = json.loads(r.read())
        with urllib.request.urlopen(base + "/json/activate/" + tab["id"], timeout=timeout):
            pass
    except (OSError, ValueError, KeyError) as exc:
        raise ChromeError(_why(exc)) from exc
    return str(tab["id"])


@dataclass
class FillResult:
    url: str
    filled: list[str] = field(default_factory=list)
    missed: list[str] = field(default_factory=list)
    problem: str | None = None


_SIGNED_OUT = ("/login", "/checkpoint", "/authwall", "/uas/")


def fill_form(
    cdp_url: str | None,
    url: str,
    fields: list[list[str | None]],
    *,
    pause: tuple[float, float] = (0.6, 1.6),
    timeout_s: float = 30,
) -> FillResult:
    """Open a LinkedIn edit form in a new tab and type the values into the fields with these labels, at a
    person's pace. Never clicks Save; the tab stays open for you. Fields that can't be found are reported."""
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    url = check_linkedin_url(url)
    tab_id = open_tab(cdp_url, url)
    result = FillResult(url=url)
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.connect_over_cdp(_cdp(cdp_url))
        except PlaywrightError as exc:
            raise ChromeError(_why(exc)) from exc
        page = None
        deadline = time.monotonic() + 10
        while page is None and time.monotonic() < deadline:
            for ctx in browser.contexts:
                for p in ctx.pages:
                    try:
                        cdp = ctx.new_cdp_session(p)
                        info = cdp.send("Target.getTargetInfo")
                        cdp.detach()
                    except PlaywrightError:
                        continue
                    if info.get("targetInfo", {}).get("targetId") == tab_id:
                        page = p
            if page is None:
                time.sleep(0.5)
        if page is None:
            result.problem = "Opened the page, but couldn't attach to its tab. Fill it in yourself."
            return result
        with contextlib.suppress(PlaywrightError):
            page.wait_for_load_state("domcontentloaded", timeout=timeout_s * 1000)
        if any(s in page.url for s in _SIGNED_OUT):
            result.problem = "LinkedIn asks you to sign in. Sign in in Job Agent Chrome, then try again."
            return result
        for label, value in fields:
            if not value or not label:
                continue
            time.sleep(random.uniform(*pause))
            box = page.get_by_label(label, exact=False).first
            try:
                box.wait_for(state="visible", timeout=8000)
                box.click()
                box.fill("")
                box.press_sequentially(str(value), delay=random.randint(25, 60))
                result.filled.append(label)
            except PlaywrightError:
                result.missed.append(label)
        # disconnect without closing anything: the tab stays open for you to check and Save
    return result
