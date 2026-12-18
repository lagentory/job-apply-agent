"""`jobagent search`: search pages -> cards -> quick checks in code -> job pages for new jobs -> jobs table.

Read-only on LinkedIn. Every navigation and the 'Next' click go through the session's guards (pacing, stop file,
checkpoint/CAPTCHA/rate-limit detection). Per search, result pages are collected first (so the list is never
re-opened), then only new jobs that pass the card checks get their job page opened. Full rule filtering and
matching are Phase 3.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass, field

from jobagent.browser.pages.job_search import JobDetailPage, JobSearchPage, build_search_url
from jobagent.config import SearchCriteria
from jobagent.search.models import JobCard
from jobagent.search.repo import DISCOVERED, FILTERED_OUT, JobsRepo


@dataclass
class SearchStats:
    searches: int = 0
    pages: int = 0
    cards: int = 0
    known: int = 0
    filtered: dict[str, int] = field(default_factory=dict)
    saved: int = 0
    no_description: int = 0

    def as_dict(self) -> dict:
        return asdict(self)


def card_filter_reason(card: JobCard, criteria: SearchCriteria) -> str | None:
    """Checks that need only the card. None = worth opening the job page."""
    if card.already_applied:
        return "already applied"
    if criteria.easy_apply_only and not card.easy_apply:
        return "not Easy Apply"
    if criteria.workplace_types and card.workplace_type and card.workplace_type not in criteria.workplace_types:
        return f"workplace {card.workplace_type}"
    return None


def _collect(
    search_page: JobSearchPage, url: str, known: set[str], stats: SearchStats, *, wanted: int, max_pages: int, criteria
) -> list[JobCard]:
    """New cards from up to `max_pages` result pages; stops early once `wanted` cards pass the card checks."""
    out: list[JobCard] = []
    cards = search_page.open(url)
    page_no = 1
    while cards:
        stats.pages += 1
        stats.cards += len(cards)
        fresh = [c for c in cards if c.job_id not in known]
        stats.known += len(cards) - len(fresh)
        for c in fresh:
            known.add(c.job_id)
        out += fresh
        passing = sum(1 for c in out if card_filter_reason(c, criteria) is None)
        if passing >= wanted or page_no >= max_pages or (not fresh and page_no > 1):
            break
        cards = search_page.next_page() or []
        page_no += 1
    return out


def run_search(
    session,
    repo: JobsRepo,
    criteria: SearchCriteria,
    *,
    limit: int = 50,
    max_pages: int = 4,
    per_search: int | None = None,
    on_event: Callable[[str], None] = lambda msg: None,
    target: str | None = None,
    stats: SearchStats | None = None,
) -> SearchStats:
    """Save up to `limit` new jobs (with their job page read) across every title x location.

    `per_search` caps how many one search may save, so the first title doesn't use up the whole limit
    (default: an even share of `limit`, at least 5)."""
    stats = stats or SearchStats()  # shared across targets: counts add up, `limit` is this call's own
    n_searches = max(1, len(criteria.titles) * len(criteria.locations))
    per_search = per_search or max(5, -(-limit // n_searches))
    limit += stats.saved
    by_workplace = repo.workplace_filtered()  # left out by an earlier place only for workplace: look again here
    known = repo.known_ids() - set(by_workplace)
    search_page, detail_page = JobSearchPage(session), JobDetailPage(session)
    for title in criteria.titles:
        for loc in criteria.locations:
            if stats.saved >= limit:
                return stats
            stats.searches += 1
            here = criteria.for_location(loc)
            url = build_search_url(
                session.base_url,
                title,
                loc.geo_id,
                easy_apply=criteria.easy_apply_only,
                posted_within_days=criteria.posted_within_days,
                workplace_types=here.workplace_types,
            )
            query = {"title": title, "location": loc.label(), "url": url}
            if target:
                query["target"] = target  # which of your job targets found it (its resume goes with it)
            on_event(f"search: {title!r} in {loc.label()}")
            quota = min(per_search, limit - stats.saved)
            cards = _collect(search_page, url, known, stats, wanted=quota, max_pages=max_pages, criteria=here)
            saved_here = 0
            on_event(f"  {len(cards)} new of {stats.cards} cards so far")
            for card in cards:
                if not card.workplace_type and by_workplace.get(card.job_id):
                    card = card.model_copy(update={"workplace_type": by_workplace[card.job_id]})
                reason = card_filter_reason(card, here)  # this place's own workplace types (Canada: remote only)
                if reason:
                    stats.filtered[reason] = stats.filtered.get(reason, 0) + 1
                    repo.save(card, status=FILTERED_OUT, reason=reason, search=query)
                    continue
                if saved_here >= quota:
                    known.discard(card.job_id)  # not looked at: a later search may pick it up
                    continue
                posting = detail_page.read(card)
                # the card often doesn't say; the job page does. LinkedIn's own workplace filter isn't reliable
                if (
                    here.workplace_types
                    and posting.workplace_type
                    and posting.workplace_type not in here.workplace_types
                ):
                    reason = f"workplace {posting.workplace_type}"
                    stats.filtered[reason] = stats.filtered.get(reason, 0) + 1
                    repo.save(posting, status=FILTERED_OUT, reason=reason, search=query)
                    on_event(
                        f"  left out {posting.title} - {posting.company}: {posting.workplace_type} ({loc.label()})"
                    )
                    continue
                if not posting.description:
                    stats.no_description += 1
                repo.save(posting, status=DISCOVERED, search=query)
                stats.saved += 1
                saved_here += 1
                on_event(f"  saved {posting.title} - {posting.company} ({posting.location or '?'})")
    return stats
