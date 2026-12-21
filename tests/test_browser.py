"""Browser guards (offline, pure) and the session against routed fake LinkedIn pages (no network)."""

from __future__ import annotations

import random
from pathlib import Path

import pytest

from jobagent.browser.guards import (
    BrowserBlocked,
    DailyCap,
    DailyCapReached,
    KillSwitch,
    Pacer,
    PageState,
    StopRequested,
    detect,
    is_member_page,
)
from jobagent.browser.session import BrowserSession, open_session
from jobagent.core.pilot import LocalBrowserSessionProvider
from jobagent.memory.repos import UsersRepo

# ------------------------------------------------------------------ detect


@pytest.mark.parametrize(
    ("url", "html", "text", "status", "state"),
    [
        ("https://www.linkedin.com/feed/", "<main>feed</main>", "Start a post", 200, PageState.OK),
        ("https://www.linkedin.com/login?session_redirect=x", "", "", 200, PageState.LOGIN_WALL),
        ("https://www.linkedin.com/authwall?trk=x", "", "", 200, PageState.LOGIN_WALL),
        ("https://www.linkedin.com/uas/login", "", "", 200, PageState.LOGIN_WALL),
        ("https://www.linkedin.com/checkpoint/lg/login-submit", "", "", 200, PageState.LOGIN_WALL),
        ("https://www.linkedin.com/checkpoint/challenge/AgE", "", "", 200, PageState.CHECKPOINT),
        ("https://www.linkedin.com/feed/", "", "Let's do a quick security check", 200, PageState.CHECKPOINT),
        (
            "https://www.linkedin.com/feed/",
            '<iframe src="https://client-api.arkoselabs.com/fc/x"></iframe>',
            "",
            200,
            PageState.CAPTCHA,
        ),
        ("https://www.linkedin.com/feed/", "", "", 999, PageState.RATE_LIMITED),
        ("https://www.linkedin.com/feed/", "", "", 429, PageState.RATE_LIMITED),
        ("https://www.linkedin.com/jobs/", "", "We noticed unusual activity", 200, PageState.RATE_LIMITED),
        ("https://www.linkedin.com/", '<input name="session_password" type="password">', "", 200, PageState.LOGIN_WALL),
    ],
)
def test_detect(url, html, text, status, state):
    assert detect(url, html, text, status).state is state


def test_detect_ignores_captcha_words_outside_frames():
    html = "<script>var captchaEnabled=false;</script><main>feed</main>"
    assert detect("https://www.linkedin.com/feed/", html, "feed").ok


def test_member_pages():
    assert is_member_page("https://www.linkedin.com/feed/")
    assert is_member_page("https://www.linkedin.com/in/someone/")
    assert not is_member_page("https://www.linkedin.com/")
    assert not is_member_page("https://www.linkedin.com/login")


# ------------------------------------------------------------------ guards


def test_pacer_stays_in_bounds_and_sleeps():
    slept: list[float] = []
    pacer = Pacer(2.0, 6.0, rng=random.Random(1), sleep=slept.append)
    delays = [pacer.wait() for _ in range(50)]
    assert all(2.0 <= d <= 6.0 for d in delays)
    assert slept == delays


def test_pacer_rejects_bad_range():
    with pytest.raises(ValueError):
        Pacer(5.0, 1.0)


def test_kill_switch(tmp_path: Path):
    kill = KillSwitch(tmp_path / "STOP")
    kill.check()
    (tmp_path / "STOP").write_text("")
    with pytest.raises(StopRequested):
        kill.check()


def test_daily_cap_counts_only_this_users_submissions_today(make_user):
    ctx, conn = make_user("alice")
    UsersRepo(conn).ensure("bob")
    for uid in ("alice", "bob"):
        conn.execute("INSERT INTO jobs (user_id, job_id, status) VALUES (?, 'j1', 'X')", (uid,))
    rows = [
        ("a1", "alice", "datetime('now')"),
        ("a2", "alice", "datetime('now', '-2 days')"),
        ("a3", "alice", "NULL"),
        ("b1", "bob", "datetime('now')"),
    ]
    for app_id, uid, submitted in rows:
        conn.execute(
            "INSERT INTO applications (id, user_id, job_id, mode, submitted_at)"
            f" VALUES (?, ?, 'j1', 'review', {submitted})",
            (app_id, uid),
        )
    cap = DailyCap(conn, "alice", 2)
    assert cap.used_today() == 1
    assert cap.remaining() == 1
    cap.check()
    with pytest.raises(DailyCapReached):
        DailyCap(conn, "alice", 1).check()


def test_session_spec_per_user_and_cdp(make_user):
    ctx, _ = make_user("alice")
    spec = LocalBrowserSessionProvider(ctx.data_dir).session_for("alice")
    assert spec.profile_dir == ctx.data_dir / "users" / "alice" / "browser-profile"
    assert spec.cdp_url is None
    assert LocalBrowserSessionProvider(ctx.data_dir, "http://localhost:9222").session_for("alice").cdp_url


def test_export_skips_browser_profile(make_user, tmp_path: Path):
    ctx, conn = make_user("alice")
    cookies = ctx.paths.root / "browser-profile" / "Default" / "Cookies"
    cookies.parent.mkdir(parents=True)
    cookies.write_text("secret")
    out = UsersRepo(conn).export(ctx, tmp_path / "export")
    assert (out / "files").exists()
    assert not (out / "files" / "browser-profile").exists()


# ------------------------------------------------------------------ session (real Chromium, local fake site)

FEED = "<html><body><main><h1>Feed</h1><p>Start a post</p></main></body></html>"
LOGIN = (
    '<html><body><form><input name="session_key"><input name="session_password" type="password"></form></body></html>'
)


class _FakeLinkedIn:
    """Local HTTP server standing in for linkedin.com: real redirects, never the network."""

    def __init__(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        self.mapping: dict[str, tuple[int, str, str | None]] = {}
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                path = self.path.split("?")[0]
                status, body, redirect = fake.mapping.get(path, (404, "<main>not found</main>", None))
                if redirect:
                    self.send_response(302)
                    self.send_header("Location", fake.base + redirect)
                    self.end_headers()
                    return
                data = body.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def page():
    from playwright.sync_api import Error, sync_playwright

    fake = _FakeLinkedIn()
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(channel="chrome", headless=True)
        except Error:
            try:
                browser = pw.chromium.launch(headless=True)
            except Error as exc:
                fake.close()
                pytest.skip(f"no browser for Playwright: {str(exc).splitlines()[0]}")
        pg = browser.new_context().new_page()
        # anything not on the local fake site is blocked, so a test can never reach the real network
        pg.route("**/*", lambda r: r.continue_() if r.request.url.startswith(fake.base) else r.abort())
        pg.fake = fake
        yield pg
        browser.close()
    fake.close()


def _route(page, mapping: dict[str, tuple[int, str, str | None]]):
    """mapping: path -> (status, html, redirect-to path or None), served by the local fake site."""
    page.fake.mapping.update(mapping)


def _session(page, tmp_path: Path) -> BrowserSession:
    return BrowserSession(
        page,
        pacer=Pacer(0, 0),
        kill=KillSwitch(tmp_path / "STOP"),
        evidence_dir=tmp_path / "evidence",
        timeout_s=10,
        base_url=page.fake.base,
    )


def test_login_status_signed_in(page, tmp_path):
    _route(page, {"/feed/": (200, FEED, None)})
    status = _session(page, tmp_path).login_status()
    assert status.logged_in
    assert status.evidence == ()


def test_login_status_redirected_to_login_wall_keeps_evidence(page, tmp_path):
    _route(page, {"/feed/": (0, "", "/login"), "/login": (200, LOGIN, None)})
    status = _session(page, tmp_path).login_status()
    assert not status.logged_in
    assert status.detection.state is PageState.LOGIN_WALL
    suffixes = sorted(p.suffix for p in status.evidence)
    assert suffixes == [".html", ".png"]
    assert all(p.exists() for p in status.evidence)


def test_goto_raises_on_rate_limit(page, tmp_path):
    _route(page, {"/feed/": (999, "<html><body>Request denied</body></html>", None)})
    with pytest.raises(BrowserBlocked) as err:
        _session(page, tmp_path).goto(page.fake.base + "/feed/")
    assert err.value.detection.state is PageState.RATE_LIMITED


def test_rate_limit_records_a_pause_but_a_quoted_question_does_not(page, tmp_path):
    from jobagent.browser import cooldown
    from tests.test_linkedin_pause import EASY_APPLY

    session = _session(page, tmp_path)
    session.cooldown_root = tmp_path / "user"
    _route(page, {"/jobs/view/1/": (200, EASY_APPLY, None)})
    assert session.goto(page.fake.base + "/jobs/view/1/").ok  # the question quotes 'Too Many Requests'
    assert cooldown.active(tmp_path / "user") is None
    _route(page, {"/jobs/view/2/": (200, "<html><body><h1>Too Many Requests</h1></body></html>", None)})
    with pytest.raises(BrowserBlocked) as err:
        session.goto(page.fake.base + "/jobs/view/2/")
    assert err.value.detection.state is PageState.RATE_LIMITED
    assert cooldown.active(tmp_path / "user")["minutes"] == 30


def test_goto_honours_stop_file_before_navigating(page, tmp_path):
    _route(page, {"/feed/": (200, FEED, None)})
    (tmp_path / "STOP").write_text("")
    with pytest.raises(StopRequested):
        _session(page, tmp_path).goto(page.fake.base + "/feed/")
    assert page.url == "about:blank"


def test_wait_for_login_sees_the_user_finish_signing_in(page, tmp_path):
    _route(page, {"/login": (200, LOGIN, None), "/feed/": (200, FEED, None)})
    session = _session(page, tmp_path)
    session.open_login_page()
    ticks = iter(range(100))

    def user_signs_in(_):
        page.goto(page.fake.base + "/feed/")  # stands in for the user submitting the form by hand

    status = session.wait_for_login(60, clock=lambda: next(ticks), sleep=user_signs_in)
    assert status.logged_in


def test_wait_for_login_times_out(page, tmp_path):
    _route(page, {"/login": (200, LOGIN, None)})
    session = _session(page, tmp_path)
    session.open_login_page()
    ticks = iter([0, 1, 2, 999])
    status = session.wait_for_login(10, clock=lambda: next(ticks), sleep=lambda _: None)
    assert not status.logged_in
    assert status.detection.state is PageState.LOGIN_WALL


def test_open_session_uses_user_settings(make_user, monkeypatch):
    ctx, _ = make_user("alice")
    seen = {}

    from contextlib import contextmanager

    @contextmanager
    def fake_open(spec, settings, *, pacer, kill, evidence_dir, cooldown_root=None):
        seen.update(
            spec=spec, settings=settings, pacer=pacer, kill=kill, evidence_dir=evidence_dir, cooldown_root=cooldown_root
        )
        yield "session"

    monkeypatch.setattr(BrowserSession, "open", staticmethod(fake_open))
    with open_session(ctx, LocalBrowserSessionProvider(ctx.data_dir), label="check") as s:
        assert s == "session"
    assert seen["pacer"].min_s == ctx.app.run.min_action_delay_s
    assert seen["kill"].stop_file == ctx.paths.root / "STOP"
    assert seen["evidence_dir"].parent == ctx.paths.screenshots
    assert seen["cooldown_root"] == ctx.paths.root  # a LinkedIn rate limit is recorded for this user
    assert seen["settings"].headless is False
