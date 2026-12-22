"""Guards that run before and after every browser action (tech-design 09 §3).

Everything here is plain code with no Playwright import, so it is tested offline.
"""

from __future__ import annotations

import random
import re
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse


class PageState(StrEnum):
    OK = "ok"
    LOGIN_WALL = "login_wall"
    CHECKPOINT = "checkpoint"
    CAPTCHA = "captcha"
    RATE_LIMITED = "rate_limited"


@dataclass(frozen=True)
class Detection:
    state: PageState
    reason: str = ""

    @property
    def ok(self) -> bool:
        return self.state is PageState.OK


class BrowserBlocked(RuntimeError):
    """LinkedIn showed a page the agent must not act on. The run pauses; the user takes over."""

    def __init__(self, detection: Detection, url: str, evidence: list[Path] | None = None):
        self.detection = detection
        self.url = url
        self.evidence = evidence or []
        super().__init__(f"{detection.state.value}: {detection.reason} ({url})")


class StopRequested(RuntimeError):
    """The user asked the agent to stop (STOP file)."""


class DailyCapReached(RuntimeError):
    pass


# ------------------------------------------------------------- page state

_LOGIN_PATHS = ("/login", "/uas/login", "/authwall", "/signup", "/checkpoint/lg/login", "/checkpoint/rm/sign-in")
_CHECKPOINT_PATHS = ("/checkpoint/",)
# pages a signed-out visitor is redirected away from, so reaching one means the session is signed in
_MEMBER_PATHS = ("/feed", "/in/", "/jobs", "/mynetwork", "/messaging", "/notifications", "/my-items")

_LOGIN_FORM = re.compile(r"""name=["']session_password["']""", re.I)
_CAPTCHA_FRAME = re.compile(r"""<iframe[^>]+src=["'][^"']*(arkoselabs|captcha|funcaptcha)""", re.I)
_RATE_LIMIT_TEXT = re.compile(
    r"(unusual activity|too many requests|you.ve reached the (weekly|commercial use|daily) limit|"
    r"temporarily restricted)",
    re.I,
)
_CHECKPOINT_TEXT = re.compile(r"(let.s do a quick security check|verify (that )?you.re (a )?human)", re.I)
_RATE_LIMIT_STATUS = {429, 999}  # LinkedIn answers bots with HTTP 999


def detect(url: str, html: str = "", text: str = "", status: int | None = None) -> Detection:
    """Classify a LinkedIn page. Anything other than OK means: stop, keep evidence, let the user handle it."""
    path = urlparse(url).path.lower()
    if status in _RATE_LIMIT_STATUS:
        return Detection(PageState.RATE_LIMITED, f"HTTP {status}")
    if any(path.startswith(p) for p in _LOGIN_PATHS):
        return Detection(PageState.LOGIN_WALL, f"redirected to {path}")
    if any(path.startswith(p) for p in _CHECKPOINT_PATHS):
        return Detection(PageState.CHECKPOINT, f"security checkpoint {path}")
    if _CAPTCHA_FRAME.search(html):
        return Detection(PageState.CAPTCHA, "CAPTCHA frame on page")
    outside = None  # the page's own text, without forms and job descriptions (computed only when needed)
    for pattern, state in ((_CHECKPOINT_TEXT, PageState.CHECKPOINT), (_RATE_LIMIT_TEXT, PageState.RATE_LIMITED)):
        m = pattern.search(text)
        if not m:
            continue
        # A job's description or an application question can quote these words ("...rejects calls with 'Too Many
        # Requests' (HTTP 429)"). Only LinkedIn's own message counts: the words must also be outside forms and
        # job descriptions.
        if html:
            outside = page_text_outside_forms(html) if outside is None else outside
            if not pattern.search(outside):
                continue
        return Detection(state, f"page says {m.group(0)!r}")
    if _LOGIN_FORM.search(html):
        return Detection(PageState.LOGIN_WALL, "sign-in form on page")
    return Detection(PageState.OK)


# Elements whose text is written by employers or by you, never by LinkedIn about the session.
_CONTENT_TAGS = {"form", "label", "legend", "textarea", "select", "option", "input", "script", "style", "template"}
_CONTENT_CLASSES = (
    "jobs-description",
    "jobs-box__html-content",
    "jobs-easy-apply-form",
    "fb-dash-form-element",
    "jobs-easy-apply-content",
    "show-more-less-html",
)
_FIELD_ROLES = {"textbox", "combobox", "listbox", "radiogroup", "group", "checkbox", "radio", "spinbutton"}
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}

# The buttons that move an Easy Apply dialog on. While one is offered, LinkedIn isn't blocking: the dialog's text is
# the application (its last page shows your answers as plain text, with no form fields to recognise them by).
_STEP_BUTTON = re.compile(r"(submit application|next|continue to next step|review( your application)?)", re.I)


class _OutsideForms(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.depth = 0  # >0 while inside content to ignore
        self.stack: list[bool] = []  # per open element: did it start an ignored region
        self.alert = 0  # >0 inside role=alert / feedback (LinkedIn's own messages, kept even inside a form)
        self.alerts: list[bool] = []
        self.parts: list[str] = []
        self.field_names: list[str] = []  # each form field's accessible name: the question's own words
        self.alert_parts: set[int] = set()  # indexes in parts that came from an alert
        self.dialogs: list[list[int | bool]] = []  # open dialogs: [element depth, first part, offers a step button]
        self.button: tuple[int, list[str]] | None = None  # the open button: (element depth, its text)

    def _field_name(self, tag: str, a: dict[str, str | None]) -> None:
        role = a.get("role") or ""
        if tag in ("input", "textarea", "select") or role in _FIELD_ROLES:
            for key in ("aria-label", "placeholder"):
                if a.get(key):
                    self.field_names.append(" ".join(str(a[key]).split()))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        cls = a.get("class") or ""
        is_alert = a.get("role") == "alert" or "artdeco-inline-feedback" in cls or "artdeco-toast" in cls
        self._field_name(tag, a)
        if tag in _VOID:
            return
        ignored = tag in _CONTENT_TAGS or any(c in cls for c in _CONTENT_CLASSES)
        self.stack.append(ignored)
        self.alerts.append(is_alert)
        self.depth += ignored
        self.alert += is_alert
        if tag == "dialog" or a.get("role") == "dialog":
            self.dialogs.append([len(self.stack), len(self.parts), False])
        elif tag == "button" and self.dialogs:
            self.button = (len(self.stack), [])

    def handle_endtag(self, tag: str) -> None:
        if tag in _VOID or not self.stack:
            return
        depth = len(self.stack)
        if self.button and self.button[0] == depth:
            if self.dialogs and _STEP_BUTTON.fullmatch(" ".join("".join(self.button[1]).split())):
                self.dialogs[-1][2] = True
            self.button = None
        if self.dialogs and self.dialogs[-1][0] == depth:
            _, first, working = self.dialogs.pop()
            if working:
                for i in range(first, len(self.parts)):
                    if i not in self.alert_parts:
                        self.parts[i] = " "
        self.depth -= self.stack.pop()
        self.alert -= self.alerts.pop()

    def handle_data(self, data: str) -> None:
        if self.button:
            self.button[1].append(data)
        if self.depth == 0 or self.alert > 0:
            if self.alert > 0:
                self.alert_parts.add(len(self.parts))
            self.parts.append(data)


def page_text_outside_forms(html: str) -> str:
    """The page's text without forms, questions and job descriptions (LinkedIn's alerts inside forms are kept)."""
    parser = _OutsideForms()
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # noqa: BLE001  malformed HTML: fall back to judging the whole page
        return html
    text = " ".join("".join(parser.parts).split())
    # LinkedIn's Easy Apply has no <form>/<label> tags and scrambled class names; a question shows as plain text
    # beside its field, in the same words as the field's name. Take those words out.
    for name in sorted(set(parser.field_names), key=len, reverse=True):
        if len(name) >= 12:
            text = text.replace(name, " ")
    return text


def is_member_page(url: str) -> bool:
    """True on pages LinkedIn only shows to signed-in members."""
    path = urlparse(url).path.lower()
    return any(path.startswith(p) for p in _MEMBER_PATHS)


# ----------------------------------------------------------------- pacing


@dataclass
class Pacer:
    """Random human-scale pause before every navigation, click or keystroke burst."""

    min_s: float
    max_s: float
    rng: random.Random = field(default_factory=random.Random)
    sleep: Callable[[float], None] = time.sleep
    total_s: float = 0.0  # all waits so far (the step log reports pacing apart from real work)

    def __post_init__(self) -> None:
        if self.min_s < 0 or self.max_s < self.min_s:
            raise ValueError(f"bad delay range [{self.min_s}, {self.max_s}]")

    def wait(self) -> float:
        delay = self.rng.uniform(self.min_s, self.max_s)
        self.sleep(delay)
        self.total_s += delay
        return delay


# ------------------------------------------------------------ kill switch


@dataclass
class KillSwitch:
    stop_file: Path

    def check(self) -> None:
        if self.stop_file.exists():
            raise StopRequested(f"stop file present: {self.stop_file} (delete it to run again)")


# --------------------------------------------------------------- daily cap


@dataclass
class DailyCap:
    """Applications submitted today (UTC, per user) must stay below the configured cap."""

    conn: sqlite3.Connection
    user_id: str
    cap: int

    def used_today(self) -> int:
        from jobagent.core.clock import day_bounds_utc, local_today

        start, end = day_bounds_utc(local_today())  # your local day (stored times are UTC)
        row = self.conn.execute(
            "SELECT COUNT(*) FROM applications WHERE user_id = ? AND submitted_at IS NOT NULL"
            " AND submitted_at >= ? AND submitted_at < ?",
            (self.user_id, start, end),
        ).fetchone()
        return int(row[0])

    def remaining(self) -> int:
        return max(0, self.cap - self.used_today())

    def check(self) -> None:
        if self.remaining() == 0:
            raise DailyCapReached(f"daily application cap reached ({self.cap})")
