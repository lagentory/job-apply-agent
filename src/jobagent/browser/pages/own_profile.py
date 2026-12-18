"""OwnProfilePage: read the signed-in user's own LinkedIn profile, read-only (tech-design 07 §7, 09 §4).

Visits the profile and each "Show all" detail page through the guarded session, scrolls each page to load
lazily rendered items, and returns the visible text per section. Nothing is clicked or edited.
Cleaning is plain code on text, so it is tested offline on saved page text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from jobagent.browser.session import BrowserSession

PROFILE_PATH = "/in/me/"

# LinkedIn detail page slug -> section name used in the snapshot
DETAIL_SECTIONS: dict[str, str] = {
    "experience": "experience",
    "education": "education",
    "skills": "skills",
    "certifications": "certifications",
    "projects": "projects",
    "languages": "languages",
    "volunteering-experiences": "volunteering",
    "honors": "honors",
    "courses": "courses",
}

# Everything after one of these lines is footer, sidebar or ads.
_END_MARKERS = (
    "Profile language",
    "Who your viewers also viewed",
    "People also viewed",
    "People you may know",
    "You might like",
    "LinkedIn Corporation ©",
)
_EMPTY_MARKERS = ("Nothing to see for now",)
_UI_LINES = {
    "All",
    "Industry Knowledge",
    "Tools & Technologies",
    "Interpersonal Skills",
    "Other Skills",
    "Show all",
    "Show more",
    "Show less",
    "… more",
    "…see more",
    "... more",
    "Private to you",
}
_UI_PATTERNS = (
    re.compile(r"^You.ve added the maximum number of skills$"),
    re.compile(r"from connected apps sync automatically", re.I),
    re.compile(r"^Add (licenses|projects|languages|volunteer|honors|courses|skills)", re.I),
)


@dataclass
class LinkedInSnapshot:
    profile_url: str
    sections: dict[str, str]
    captured_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat(timespec="seconds"))

    def text(self) -> str:
        """All non-empty sections as one document, in a fixed order, for the normalizer and fact checks."""
        parts = [f"## {name.upper()}\n{body}" for name, body in self.sections.items() if body.strip()]
        return "\n\n".join(parts)


def _lines(text: str) -> list[str]:
    return [ln.strip() for ln in text.replace("\r", "").split("\n")]


def _squeeze(lines: list[str]) -> str:
    """Drop blank runs; keep one blank line between blocks."""
    out: list[str] = []
    for ln in lines:
        if not ln and (not out or not out[-1]):
            continue
        out.append(ln)
    return "\n".join(out).strip()


def _cut_footer(lines: list[str]) -> list[str]:
    for i, ln in enumerate(lines):
        if ln in _END_MARKERS or any(ln.startswith(m) for m in _END_MARKERS):
            return lines[:i]
        # footer block starts with "About" directly followed by "Accessibility"
        if ln == "About" and "Accessibility" in [x for x in lines[i + 1 : i + 4] if x]:
            return lines[:i]
    return lines


def clean_detail(text: str) -> str:
    """Text of one "Show all" detail page -> just its entries ('' when the section is empty)."""
    lines = _cut_footer(_lines(text))
    if any(m in ln for ln in lines for m in _EMPTY_MARKERS):
        return ""
    kept = [ln for ln in lines if ln not in _UI_LINES and not any(p.search(ln) for p in _UI_PATTERNS)]
    return _squeeze(kept)


def clean_top(text: str) -> str:
    """Main profile page -> header (name, pronouns, headline, location) and the About text."""
    lines = _cut_footer(_lines(text))
    header: list[str] = []
    for ln in lines:
        if ln in ("·", "Contact info") or ln.endswith("connections") or ln.endswith("followers"):
            break
        header.append(ln)
    about: list[str] = []
    if "About" in lines:
        for ln in lines[lines.index("About") + 1 :]:
            if ln in ("Activity", "Top skills", "Experience", "Featured") or ln in _UI_LINES:
                break
            about.append(ln)
    parts = [_squeeze(header)]
    if any(about):
        parts.append("About\n" + _squeeze(about))
    return "\n\n".join(p for p in parts if p)


class OwnProfilePage:
    """Reads the signed-in member's own profile. Every navigation goes through the session's guards."""

    MAX_SCROLLS = 40

    def __init__(self, session: BrowserSession, *, on_section=None):
        self.session = session
        self.page = session.page
        self.on_section = on_section or (lambda name, chars: None)

    def read(self) -> LinkedInSnapshot:
        self.session.goto(self.session.base_url + PROFILE_PATH)
        self.page.wait_for_timeout(2500)
        base = self.page.url.split("?")[0].rstrip("/")
        sections = {"top": clean_top(self._main_text())}
        self.on_section("top", len(sections["top"]))
        for slug, name in DETAIL_SECTIONS.items():
            self.session.goto(f"{base}/details/{slug}/")
            self.page.wait_for_timeout(2000)
            self._load_all()
            sections[name] = clean_detail(self._main_text())
            self.on_section(name, len(sections[name]))
        return LinkedInSnapshot(profile_url=base + "/", sections=sections)

    def _main_text(self) -> str:
        main = self.page.locator("main")
        return main.first.inner_text() if main.count() else ""

    def _load_all(self) -> None:
        """Scroll the page's scrolling panel (LinkedIn scrolls <main>, not the window) until nothing new loads."""
        last, still = -1, 0
        for _ in range(self.MAX_SCROLLS):
            self.page.evaluate(
                """() => {
                  window.scrollTo(0, document.documentElement.scrollHeight);
                  for (const e of document.querySelectorAll('main')) e.scrollTop = e.scrollHeight;
                }"""
            )
            self.page.wait_for_timeout(1200)
            size = len(self._main_text())
            still = still + 1 if size == last else 0
            if still >= 2:
                return
            last = size
