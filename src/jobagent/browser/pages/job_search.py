"""JobSearchPage and JobDetailPage: LinkedIn job search results and a job's own page, read-only (tech-design 11 §3).

LinkedIn's current search page (/jobs/search-results/) marks each result with
componentkey="job-card-component-ref-<job id>"; location is a numeric geoId. The job page has the description in
the [data-testid="expandable-text-box"] under the "About the job" heading. Parsing of the visible text is plain
code, tested offline.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING
from urllib.parse import urlencode

from jobagent.search.models import JobCard, JobPosting, Workplace

if TYPE_CHECKING:
    from jobagent.browser.session import BrowserSession

SEARCH_PATH = "/jobs/search-results/"
PAGE_SIZE = 25
_WT_CODE = {"onsite": "1", "remote": "2", "hybrid": "3"}
_WT_TEXT: dict[str, Workplace] = {"remote": "remote", "hybrid": "hybrid", "on-site": "onsite", "onsite": "onsite"}

_VERIFIED = re.compile(r"\s*\(Verified job\)\s*$")
_LOC_TYPE = re.compile(r"^(?P<loc>.*?)\s*\((?P<wt>Remote|Hybrid|On-site)\)\s*$", re.I)
_SALARY = re.compile(r"(\$|€|£|\bCAD\b|\bUSD\b|/yr|/hr|/month|\bK\b.*\byr\b)", re.I)
_POSTED = re.compile(r"^(Posted|Reposted)\b|^\d+\s+(minute|hour|day|week|month)s?\s+ago$", re.I)
_APPLIED = re.compile(r"^Applied\b|^Application (submitted|sent)", re.I)
_EMPLOYMENT = re.compile(r"^(Full-time|Part-time|Contract|Temporary|Internship|Volunteer|Other)$", re.I)
_APPLICANTS = re.compile(r"(Over \d[\d,]* applicants|\d[\d,]* applicants?|\d[\d,]* people clicked apply)", re.I)
_PAGE_TITLE = re.compile(r"^(?:\(\d+\)\s*)?(?P<title>.+?) \| (?P<company>[^|]+?) \| LinkedIn$")
_TOP_END = (
    "About the job",
    "Use AI to assess how you fit",
    "Show match details",
    "People you can reach out to",
    "Meet the hiring team",
)


def build_search_url(
    base: str,
    keywords: str,
    geo_id: str | None,
    *,
    easy_apply: bool = True,
    posted_within_days: int | None = None,
    workplace_types: list[str] | None = None,
) -> str:
    params: dict[str, str] = {"keywords": keywords}
    if geo_id:
        params["geoId"] = geo_id
    if easy_apply:
        params["f_AL"] = "true"
    if posted_within_days:
        params["f_TPR"] = f"r{posted_within_days * 86400}"
    if workplace_types:  # LinkedIn may drop this; cards are filtered in code as well
        params["f_WT"] = ",".join(_WT_CODE[w] for w in workplace_types)
    return f"{base.rstrip('/')}{SEARCH_PATH}?{urlencode(params)}"


def split_location(text: str | None) -> tuple[str | None, Workplace | None]:
    """'Vancouver, BC (Remote)' -> ('Vancouver, BC', 'remote')."""
    if not text:
        return None, None
    m = _LOC_TYPE.match(text.strip())
    if not m:
        return text.strip(), None
    return (m.group("loc") or None), _WT_TEXT[m.group("wt").lower()]


def parse_card(job_id: str, lines: list[str], base: str = "https://www.linkedin.com") -> JobCard | None:
    """Card `<p>` texts by position: title, company, location, then badges. None if it doesn't look like a card.

    Positions matter: an empty title must not let the company move up into its place (LinkedIn renders the visible
    title only for cards in view), so the first two lines must be non-empty."""
    lines = [(ln or "").strip() for ln in lines]
    if len(lines) < 2 or not lines[0] or not lines[1] or not job_id.isdigit():
        return None
    lines = lines[:3] + [ln for ln in lines[3:] if ln and ln != "·"]
    title, company = _VERIFIED.sub("", lines[0]), lines[1]
    location, workplace = split_location(lines[2] if len(lines) > 2 else None)
    card = JobCard(
        job_id=job_id,
        url=f"{base.rstrip('/')}/jobs/view/{job_id}/",
        title=title,
        company=company,
        location=location,
        workplace_type=workplace,
    )
    for ln in lines[3:]:
        if ln == "Easy Apply":
            card.easy_apply = True
        elif _APPLIED.search(ln):
            card.already_applied = True
            card.badges.append(ln)
        elif _POSTED.search(ln):
            card.posted = card.posted or ln
        elif card.salary_text is None and _SALARY.search(ln) and any(ch.isdigit() for ch in ln):
            card.salary_text = ln
        else:
            card.badges.append(ln)
    return card


def parse_page_title(page_title: str) -> dict:
    """'Senior Software Engineer | Arbia | LinkedIn' -> title and company (the job page's own, so they win)."""
    m = _PAGE_TITLE.match((page_title or "").strip())
    return {"title": m.group("title").strip(), "company": m.group("company").strip()} if m else {}


def parse_job_top(text: str, card: JobCard) -> dict:
    """Fields from the job page's header block (text before 'About the job')."""
    lines = [ln.strip() for ln in text.replace("\r", "").split("\n") if ln.strip()]
    for i, ln in enumerate(lines):
        if ln in _TOP_END:
            lines = lines[:i]
            break
    out: dict = {}
    for ln in lines:
        if " · " in ln and out.get("applicants") is None and (m := _APPLICANTS.search(ln)):
            out["applicants"] = m.group(1)
        if ln.lower() in _WT_TEXT and "workplace_type" not in out:
            out["workplace_type"] = _WT_TEXT[ln.lower()]
        elif _EMPLOYMENT.match(ln) and "employment_type" not in out:
            out["employment_type"] = ln
        elif ln == "Easy Apply":
            out["easy_apply"] = True
        elif _APPLIED.search(ln):
            out["already_applied"] = True
        elif "salary_text" not in out and _SALARY.search(ln) and any(ch.isdigit() for ch in ln) and " · " not in ln:
            out["salary_text"] = ln
    return out


_DESCRIPTION_JS = """() => {
  const h = [...document.querySelectorAll('h2')].find(e => e.innerText.trim() === 'About the job');
  if (!h) return null;
  let n = h;
  for (let i = 0; i < 6 && n; i++) {
    n = n.parentElement;
    const box = n && n.querySelector('[data-testid="expandable-text-box"]');
    if (box) return box.innerText;
  }
  return null;
}"""

_CARDS_JS = """() => [...document.querySelectorAll('[componentkey^="job-card-component-ref-"]')]
  .filter(c => c.getAttribute('role') === 'button')
  .map(c => ({
    id: c.getAttribute('componentkey').replace('job-card-component-ref-', ''),
    lines: [...c.querySelectorAll('p')].map(p => {
      const seen = p.querySelector('span:not([aria-hidden])'), hidden = p.querySelector('span[aria-hidden="true"]');
      return ((seen && seen.textContent.trim()) || (hidden && hidden.textContent.trim()) || p.textContent).trim();
    }),
  }))"""


def clean_description(text: str | None) -> str | None:
    if not text:
        return None
    text = re.sub(r"\n{3,}", "\n\n", text.replace("\r", "")).strip()
    text = re.sub(r"\s*…\s*more$", "", text)
    return text or None


class JobSearchPage:
    """One search (keywords + location). Results come 25 per page; 'Next' loads the following page."""

    def __init__(self, session: BrowserSession):
        self.session = session
        self.page = session.page

    def open(self, url: str) -> list[JobCard]:
        self.session.goto(url)
        return self._wait_for_cards()

    def cards(self) -> list[JobCard]:
        seen: dict[str, JobCard] = {}
        for raw in self.page.evaluate(_CARDS_JS):
            card = parse_card(raw["id"], raw["lines"], self.session.base_url)
            if card and card.job_id not in seen:
                seen[card.job_id] = card
        return list(seen.values())

    def next_page(self) -> list[JobCard] | None:
        """Click 'Next' (read-only navigation). None when there is no next page."""
        button = self.page.get_by_role("button", name=re.compile(r"^Next$"))
        if not button.count() or not button.first.is_enabled():
            return None
        before = {c.job_id for c in self.cards()}
        self.session.click(button.first)
        for _ in range(20):
            self.page.wait_for_timeout(500)
            now = self.cards()
            if now and {c.job_id for c in now} != before:
                return now
        return None

    def _wait_for_cards(self) -> list[JobCard]:
        for _ in range(16):
            cards = self.cards()
            if cards:
                return cards
            self.page.wait_for_timeout(500)
        return []


class JobDetailPage:
    def __init__(self, session: BrowserSession):
        self.session = session
        self.page = session.page

    def read(self, card: JobCard) -> JobPosting:
        self.session.goto(card.url)
        self.page.wait_for_timeout(2500)
        main = self.page.locator("main")
        text = main.first.inner_text() if main.count() else self.page.inner_text("body")
        top = parse_job_top(text, card)
        description = clean_description(self.page.evaluate(_DESCRIPTION_JS))
        data = card.model_dump()
        data.update({k: v for k, v in top.items() if v is not None})
        data.update(parse_page_title(self.page.title()))
        data["easy_apply"] = card.easy_apply or top.get("easy_apply", False)
        data["already_applied"] = card.already_applied or top.get("already_applied", False)
        return JobPosting(**data, description=description)
