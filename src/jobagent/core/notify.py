"""Notifications (tech-design 17 §4.3): one short message when a daily run ends, LinkedIn needs you, or a send
started from the web UI ends.

Channels, chosen by `[notify] channels` (default "auto"):
- **toast**: a Windows notification, when Job Agent runs on Windows itself (not in Docker). No setup.
- **ntfy**: `NOTIFY_URL` in .env, e.g. `https://ntfy.sh/<long-random-private-topic>`; the message is POSTed.
- **telegram**: `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID` in .env.

Messages carry counts and job titles only, never answers or personal data; the click link points at your own
local UI. A channel that fails is logged and skipped; it never stops a run. Secrets are never logged.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from jobagent.config import NotifySettings

PUSH = ("ntfy", "telegram")


@dataclass(frozen=True)
class Notification:
    title: str
    body: str
    high: bool = False  # LinkedIn needs you / something failed
    needs_you: bool = False  # something waits for you (reviews, questions, blocked, failed)
    path: str = "/"  # the UI page to open

    def text(self) -> str:
        return f"{self.title}: {self.body}"


Opener = Callable[..., Any]
Runner = Callable[..., Any]

_TOAST = r"""
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] > $null
$t = [Security.SecurityElement]::Escape($env:JA_TITLE)
$b = [Security.SecurityElement]::Escape($env:JA_BODY)
$u = [Security.SecurityElement]::Escape($env:JA_URL)
$open = if ($u) { " activationType='protocol' launch='$u'" } else { '' }
$xml = "<toast$open><visual><binding template='ToastGeneric'><text>$t</text><text>$b</text></binding></visual></toast>"
$doc = New-Object Windows.Data.Xml.Dom.XmlDocument
$doc.LoadXml($xml)
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
$toast = [Windows.UI.Notifications.ToastNotification]::new($doc)
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show($toast)
"""


def _toast(note: Notification, url: str, run: Runner) -> None:
    encoded = base64.b64encode(_TOAST.encode("utf-16-le")).decode()
    env = {**os.environ, "JA_TITLE": note.title, "JA_BODY": note.body, "JA_URL": url}
    out = run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded],
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if out.returncode != 0:
        raise RuntimeError((out.stderr or "").strip().splitlines()[-1:] or f"exit {out.returncode}")


def _ntfy(note: Notification, url: str, topic: str, opener: Opener) -> None:
    headers = {"Title": note.title, "Priority": "high" if note.high else "default", "Tags": "briefcase"}
    if url:
        headers["Click"] = url
    req = urllib.request.Request(topic, data=note.body.encode("utf-8"), method="POST", headers=headers)  # noqa: S310
    with opener(req, timeout=10) as resp:
        if not 200 <= resp.status < 300:
            raise RuntimeError(f"HTTP {resp.status}")


def _telegram(note: Notification, url: str, token: str, chat_id: str, opener: Opener) -> None:
    text = f"{note.title}\n{note.body}" + (f"\n{url}" if url else "")
    body = json.dumps({"chat_id": chat_id, "text": text, "disable_web_page_preview": True}).encode()
    req = urllib.request.Request(  # noqa: S310  fixed Telegram API host
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=body,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with opener(req, timeout=10) as resp:
        if not 200 <= resp.status < 300:
            raise RuntimeError(f"HTTP {resp.status}")


def _safe_error(exc: Exception) -> str:
    """Error text without URLs (a Telegram URL contains the bot token)."""
    if isinstance(exc, urllib.error.HTTPError):
        return f"HTTP {exc.code}"
    if isinstance(exc, urllib.error.URLError):
        return f"network error ({type(exc.reason).__name__})"
    if isinstance(exc, subprocess.TimeoutExpired):
        return "timed out"
    return f"{type(exc).__name__}: {str(exc)[:160]}"


def active_channels(
    settings: NotifySettings, get_secret: Callable[[str], str | None], platform: str = sys.platform
) -> list[str]:
    """The channels that will be used, in order: toast first, then push channels that are set up."""
    wanted = set(settings.channels)
    configured = {
        "ntfy": bool(get_secret("NOTIFY_URL")),
        "telegram": bool(get_secret("TELEGRAM_BOT_TOKEN") and get_secret("TELEGRAM_CHAT_ID")),
    }
    out = []
    if ("auto" in wanted or "toast" in wanted) and platform == "win32":
        out.append("toast")
    for name in PUSH:
        if ("auto" in wanted or name in wanted) and configured[name]:
            out.append(name)
    return out


def notifier(
    settings: NotifySettings,
    get_secret: Callable[[str], str | None],
    log: Callable[[str], None] = print,
    *,
    platform: str = sys.platform,
    opener: Opener = urllib.request.urlopen,
    run: Runner = subprocess.run,
    force: bool = False,
) -> Callable[[Notification | str], dict[str, bool]]:
    """`send(note)` -> {channel: delivered}. The message is always logged; channels follow the settings.

    `force` ignores `when = "needs_you"` (for `jobagent notify test`)."""
    channels = active_channels(settings, get_secret, platform)
    base = settings.ui_url.rstrip("/")

    def send(note: Notification | str) -> dict[str, bool]:
        if isinstance(note, str):
            note = Notification("Job Agent", note)
        log(note.text())
        if settings.when == "needs_you" and not (note.needs_you or note.high) and not force:
            return {}
        url = f"{base}{note.path}" if base else ""
        sent: dict[str, bool] = {}
        for name in channels:
            try:
                if name == "toast":
                    _toast(note, url, run)
                elif name == "ntfy":
                    _ntfy(note, url, get_secret("NOTIFY_URL") or "", opener)
                else:
                    token, chat = get_secret("TELEGRAM_BOT_TOKEN") or "", get_secret("TELEGRAM_CHAT_ID") or ""
                    _telegram(note, url, token, chat, opener)
                sent[name] = True
            except Exception as exc:  # noqa: BLE001  a notification must never break a run
                log(f"(notification via {name} not sent: {_safe_error(exc)})")
                sent[name] = False
        return sent

    return send
