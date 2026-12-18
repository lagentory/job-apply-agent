"""Phase 7e: notifications. Channel choice, what each channel sends, failures never break a run, secrets never
logged, "needs_you" filtering, and the daily / send-approved messages."""

from __future__ import annotations

import json
import subprocess
import urllib.error
from contextlib import contextmanager

from jobagent.config import NotifySettings
from jobagent.core.notify import Notification, active_channels, notifier
from jobagent.workflow.daily import DailyResult, daily_notification, send_notification

TOKEN = "123456:SECRET-bot-token"
SECRETS = {"NOTIFY_URL": "https://ntfy.example/private-topic", "TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_CHAT_ID": "42"}


class Resp:
    status = 200


class Opener:
    def __init__(self, fail_on: str | None = None):
        self.requests, self.fail_on = [], fail_on

    @contextmanager
    def _ctx(self):
        yield Resp()

    def __call__(self, req, timeout):
        self.requests.append(req)
        if self.fail_on and self.fail_on in req.full_url:
            raise urllib.error.HTTPError(req.full_url, 401, f"Unauthorized {req.full_url}", {}, None)
        return self._ctx()


class Run:
    def __init__(self, code: int = 0):
        self.calls, self.code = [], code

    def __call__(self, args, **kw):
        self.calls.append((args, kw))
        return subprocess.CompletedProcess(args, self.code, "", "toast failed: no notifier")


def test_channels_follow_the_settings_and_what_is_set_up():
    get = SECRETS.get
    assert active_channels(NotifySettings(), get, "win32") == ["toast", "ntfy", "telegram"]
    assert active_channels(NotifySettings(), get, "linux") == ["ntfy", "telegram"]  # Docker: no toast
    assert active_channels(NotifySettings(), {}.get, "win32") == ["toast"]
    assert active_channels(NotifySettings(), {"TELEGRAM_BOT_TOKEN": TOKEN}.get, "linux") == []  # needs the chat id
    assert active_channels(NotifySettings(channels=["ntfy"]), get, "win32") == ["ntfy"]
    assert active_channels(NotifySettings(channels=[]), get, "win32") == []


def test_each_channel_sends_the_message_with_a_link_to_the_ui():
    opener, run, logged = Opener(), Run(), []
    send = notifier(NotifySettings(), SECRETS.get, logged.append, platform="win32", opener=opener, run=run)
    note = Notification(
        "Job Agent: daily run done", "1 sent · 2 to review · 0 questions", needs_you=True, path="/reviews"
    )
    assert send(note) == {"toast": True, "ntfy": True, "telegram": True}
    assert logged == ["Job Agent: daily run done: 1 sent · 2 to review · 0 questions"]

    args, kw = run.calls[0]
    assert args[0] == "powershell.exe" and "-EncodedCommand" in args
    assert kw["env"]["JA_TITLE"] == note.title and kw["env"]["JA_URL"] == "http://localhost:8765/reviews"

    ntfy, tg = opener.requests
    assert ntfy.full_url == SECRETS["NOTIFY_URL"] and ntfy.data.decode() == note.body
    headers = {k.lower(): v for k, v in ntfy.header_items()}
    assert headers["title"] == note.title and headers["click"] == "http://localhost:8765/reviews"
    assert headers["priority"] == "default"
    assert tg.full_url.startswith("https://api.telegram.org/bot") and tg.full_url.endswith("/sendMessage")
    body = json.loads(tg.data)
    assert body["chat_id"] == "42" and note.body in body["text"] and "localhost:8765/reviews" in body["text"]


def test_a_failing_channel_is_logged_without_secrets_and_the_others_still_send():
    opener, logged = Opener(fail_on="api.telegram.org"), []
    send = notifier(NotifySettings(), SECRETS.get, logged.append, platform="win32", opener=opener, run=Run(code=1))
    assert send(Notification("Job Agent: LinkedIn needs you", "captcha", high=True)) == {
        "toast": False,
        "ntfy": True,
        "telegram": False,
    }
    text = "\n".join(logged)
    assert "telegram not sent: HTTP 401" in text and "toast not sent" in text
    assert TOKEN not in text and "SECRET" not in text
    assert {k.lower(): v for k, v in opener.requests[0].header_items()}["priority"] == "high"


def test_needs_you_only_sends_when_something_waits():
    opener, logged = Opener(), []
    settings = NotifySettings(channels=["ntfy"], when="needs_you")
    send = notifier(settings, SECRETS.get, logged.append, platform="linux", opener=opener)
    assert send(Notification("Job Agent: daily run done", "0 sent · 0 to review · 0 questions")) == {}
    assert logged and not opener.requests  # still logged
    assert send(Notification("Job Agent: daily run done", "1 to review", needs_you=True)) == {"ntfy": True}
    forced = notifier(settings, SECRETS.get, logged.append, platform="linux", opener=opener, force=True)
    assert forced(Notification("Job Agent: test", "hi")) == {"ntfy": True}


def test_daily_and_send_approved_messages():
    blocked = daily_notification(
        {}, DailyResult(status="blocked", browser="ready", message="LinkedIn needs you: captcha")
    )
    assert blocked.high and blocked.needs_you and blocked.title.endswith("LinkedIn needs you") and blocked.path == "/"
    review = daily_notification(
        {"submitted": 1, "to_review": 2, "questions": 0}, DailyResult(status="done", browser="ready")
    )
    assert review.body == "1 sent · 2 to review · 0 questions" and review.needs_you and review.path == "/reviews"
    asks = daily_notification({"questions": 1}, DailyResult(status="done", browser="ready"))
    assert asks.path == "/questions" and asks.needs_you and not asks.high
    quiet = daily_notification({"submitted": 2}, DailyResult(status="done", browser="ready"))
    assert not quiet.needs_you and not quiet.high and quiet.path == "/"
    assert daily_notification({}, DailyResult(status="partial", browser="ready")).high
    paused = daily_notification({}, DailyResult(status="stopped", browser="ready", message="stop file present"))
    assert paused.title.endswith("daily run paused") and not paused.high
    assert daily_notification({}, DailyResult(status="budget", browser="ready")).high

    note = send_notification({"1": "SUBMITTED", "2": "SUBMITTED", "3": "AWAITING_APPROVAL", "4": "FAILED"})
    assert note.body == "2 sent · 1 back to review (form changed) · 1 not sent (a new question, held or failed)"
    assert note.high and note.needs_you and note.path == "/reviews"
    ok = send_notification({"1": "SUBMITTED"})
    assert ok.body == "1 sent" and not ok.needs_you and ok.path == "/applications?status=SUBMITTED"
