"""Job search: URL builder, card and job-page parsing, the jobs table, and a full run on the local fake site."""

from __future__ import annotations

import html
from urllib.parse import parse_qs, urlparse

import pytest

from jobagent.browser.pages.job_search import (
    build_search_url,
    clean_description,
    parse_card,
    parse_job_top,
    split_location,
)
from jobagent.config import SearchCriteria, SearchLocation
from jobagent.memory.repos import UsersRepo
from jobagent.search.models import JobCard
from jobagent.search.repo import DISCOVERED, FILTERED_OUT, JobsRepo
from jobagent.search.run import card_filter_reason, run_search
from tests.test_browser import _route, _session, page  # noqa: F401  (page is a fixture)

# ------------------------------------------------------------------ URL and locations


def test_build_search_url():
    url = build_search_url(
        "https://www.linkedin.com",
        "Software Architect",
        "103366113",
        easy_apply=True,
        posted_within_days=7,
        workplace_types=["remote", "hybrid"],
    )
    u = urlparse(url)
    assert u.path == "/jobs/search-results/"
    q = {k: v[0] for k, v in parse_qs(u.query).items()}
    assert q == {
        "keywords": "Software Architect",
        "geoId": "103366113",
        "f_AL": "true",
        "f_TPR": "r604800",
        "f_WT": "2,3",
    }
    bare = parse_qs(urlparse(build_search_url("http://x", "A", None, easy_apply=False)).query)
    assert bare == {"keywords": ["A"]}


def test_search_locations_need_a_geo_id():
    assert SearchLocation.model_validate("Vancouver, BC").geo_id == "103366113"
    assert SearchLocation.model_validate("canada").geo_id == "101174742"
    assert SearchLocation.model_validate({"name": "Toronto, ON", "geo_id": "100025096"}).geo_id == "100025096"
    with pytest.raises(ValueError, match="No LinkedIn geoId known for 'Remote'"):
        SearchCriteria.model_validate({"locations": ["Remote"]})


# ------------------------------------------------------------------ parsing


def test_split_location():
    assert split_location("Vancouver, BC (Remote)") == ("Vancouver, BC", "remote")
    assert split_location("Mesa, AZ (On-site)") == ("Mesa, AZ", "onsite")
    assert split_location("Canada (Hybrid)") == ("Canada", "hybrid")
    assert split_location("Toronto, ON") == ("Toronto, ON", None)
    assert split_location(None) == (None, None)


def test_parse_card():
    card = parse_card(
        "4000000001",
        [
            "Staff Engineer, Agentic AI (Remote) (Verified job)",
            "Syndesus, Inc.",
            "Vancouver, BC (Remote)",
            "180K CAD/yr - 300K CAD/yr",
            "Actively reviewing applicants",
            "Posted 3 days ago",
            "·",
            "Easy Apply",
        ],
    )
    assert card.title == "Staff Engineer, Agentic AI (Remote)"
    assert (card.company, card.location, card.workplace_type) == ("Syndesus, Inc.", "Vancouver, BC", "remote")
    assert card.salary_text == "180K CAD/yr - 300K CAD/yr"
    assert card.posted == "Posted 3 days ago" and card.easy_apply and not card.already_applied
    assert card.badges == ["Actively reviewing applicants"]
    assert card.url == "https://www.linkedin.com/jobs/view/4000000001/"

    applied = parse_card("1", ["Architect", "Acme", "Canada (Remote)", "Applied 2 days ago"])
    assert applied.already_applied and not applied.easy_apply
    assert parse_card("x", ["a", "b"]) is None and parse_card("1", ["only title"]) is None
    # A card not yet in view has an empty title: never shift the company into the title's place.
    assert parse_card("1", ["", "Arbia", "Vancouver, BC (Hybrid)", "Posted 4 hours ago"]) is None


def test_parse_page_title():
    from jobagent.browser.pages.job_search import parse_page_title

    assert parse_page_title("Senior Software Engineer | Arbia | LinkedIn") == {
        "title": "Senior Software Engineer",
        "company": "Arbia",
    }
    assert parse_page_title("(3) Staff Engineer, AI | Syndesus, Inc. | LinkedIn")["title"] == "Staff Engineer, AI"
    assert parse_page_title("LinkedIn") == {}


def test_parse_job_top_and_description():
    text = """Syndesus, Inc.
Staff Engineer, Agentic AI (Remote)
Vancouver, BC · Reposted 6 days ago · Over 100 applicants
Promoted by hirer · Actively reviewing applicants
180K CAD/yr - 300K CAD/yr
Remote
Full-time
Easy Apply
Save
Meet the hiring team
Someone · 2nd
About the job
Remote
Contract"""
    top = parse_job_top(text, JobCard(job_id="1", url="u", title="t", company="c"))
    assert top == {
        "applicants": "Over 100 applicants",
        "salary_text": "180K CAD/yr - 300K CAD/yr",
        "workplace_type": "remote",
        "employment_type": "Full-time",
        "easy_apply": True,
    }
    assert clean_description("Build agents.\n\n\n\nShip them.\n… more") == "Build agents.\n\nShip them."
    assert clean_description("  ") is None


def test_card_filter_reason():
    crit = SearchCriteria(locations=["Canada"], workplace_types=["remote", "hybrid"], easy_apply_only=True)
    card = JobCard(job_id="1", url="u", title="t", company="c", workplace_type="remote", easy_apply=True)
    assert card_filter_reason(card, crit) is None
    assert card_filter_reason(card.model_copy(update={"workplace_type": "onsite"}), crit) == "workplace onsite"
    assert card_filter_reason(card.model_copy(update={"easy_apply": False}), crit) == "not Easy Apply"
    assert card_filter_reason(card.model_copy(update={"already_applied": True}), crit) == "already applied"
    assert card_filter_reason(card.model_copy(update={"workplace_type": None}), crit) is None  # unknown: look


# ------------------------------------------------------------------ jobs table


def test_jobs_repo_upsert_keeps_later_status_and_is_per_user(make_user):
    ctx, conn = make_user("alice")
    bob, _ = make_user("bob")
    repo = JobsRepo(ctx, conn)
    card = JobCard(job_id="7", url="u", title="Architect", company="Acme", salary_text="$1")
    repo.save(card, status=FILTERED_OUT, reason="not Easy Apply", search={"title": "Architect"})
    row = repo.get("7")
    assert row["status"] == FILTERED_OUT and '"not Easy Apply"' in row["match_json"]
    repo.save(card, status=DISCOVERED)
    assert repo.get("7")["status"] == DISCOVERED and repo.get("7")["salary_text"] == "$1"
    conn.execute("UPDATE jobs SET status = 'MATCHED' WHERE job_id = '7'")
    repo.save(card.model_copy(update={"title": "Lead Architect"}), status=DISCOVERED)
    assert repo.get("7")["status"] == "MATCHED" and repo.get("7")["title"] == "Lead Architect"
    assert repo.counts() == {"MATCHED": 1}
    assert JobsRepo(bob, conn).known_ids() == set() and JobsRepo(bob, conn).get("7") is None
    UsersRepo(conn).delete(ctx)
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0


# ------------------------------------------------------------------ full run on the local fake site


def _card(job_id: str, title: str, company: str, location: str, *extra: str) -> str:
    # Like live LinkedIn: the visible title span is empty until the card scrolls into view; the hidden copy has it.
    t = f'<p><span></span><span aria-hidden="true">{html.escape(title.replace(" (Verified job)", ""))}</span></p>'
    ps = t + "".join(f"<p>{html.escape(x)}</p>" for x in (company, location, *extra))
    return f'<div role="button" componentkey="job-card-component-ref-{job_id}"><div>{ps}</div></div>'


PAGE1 = [
    _card(
        "101", "Software Architect (Verified job)", "Acme", "Vancouver, BC (Remote)", "Posted 1 day ago", "Easy Apply"
    ),
    _card("102", "Solutions Architect", "Globex", "Vancouver, BC (On-site)", "Easy Apply"),
    _card("103", "Staff Engineer", "Initech", "Canada (Hybrid)", "$150K/yr", "Easy Apply"),
]
PAGE2 = [
    _card("104", "Principal Engineer", "Umbrella", "Canada (Remote)", "Applied 3 days ago"),
    _card("105", "AI Architect", "Hooli", "Vancouver, BC (Remote)", "Easy Apply"),
]


def _results_page() -> str:
    page2 = html.escape("".join(PAGE2), quote=True)
    return f"""<html><body><main><div id="list">{"".join(PAGE1)}</div>
<button id="next" onclick="document.getElementById('list').innerHTML = this.dataset.next;
  this.remove();" data-next="{page2}">Next</button></main></body></html>"""


def _job_page(title: str, company: str) -> str:
    head = f"<html><head><title>{title} | {company} | LinkedIn</title></head>"
    return (
        head
        + f"""<body><main><p>{company}</p><p>{title}</p>
<p>Vancouver, BC · Posted 1 day ago · 12 applicants</p><p>Remote</p><p>Full-time</p><p>Easy Apply</p>
<div><div><h2>About the job</h2></div><div><span data-testid="expandable-text-box"><p>Build {title} things.</p>
<p>Requirements: 10 years.</p></span></div></div></main></body></html>"""
    )


def _site(page):  # noqa: F811
    mapping = {"/jobs/search-results/": (200, _results_page(), None)}
    for jid, title, company in [
        ("101", "Software Architect", "Acme"),
        ("103", "Staff Engineer", "Initech"),
        ("105", "AI Architect", "Hooli"),
    ]:
        mapping[f"/jobs/view/{jid}/"] = (200, _job_page(title, company), None)
    _route(page, mapping)


CRITERIA = SearchCriteria(
    titles=["Software Architect"],
    locations=["Vancouver, BC"],
    workplace_types=["remote", "hybrid"],
    easy_apply_only=True,
    posted_within_days=7,
)


def test_run_search_end_to_end(page, tmp_path, make_user):  # noqa: F811
    _site(page)
    ctx, conn = make_user("alice")
    repo = JobsRepo(ctx, conn)
    events: list[str] = []
    stats = run_search(_session(page, tmp_path), repo, CRITERIA, limit=10, max_pages=3, on_event=events.append)
    assert (stats.pages, stats.cards, stats.saved, stats.known) == (2, 5, 3, 0)
    assert stats.filtered == {"workplace onsite": 1, "already applied": 1}
    job = repo.get("101")
    assert job["status"] == DISCOVERED and job["title"] == "Software Architect" and job["workplace_type"] == "remote"
    assert job["description"] == "Build Software Architect things.\nRequirements: 10 years." or job[
        "description"
    ].startswith("Build Software Architect things.")
    assert job["employment_type"] == "Full-time" and job["applicants"] == "12 applicants"
    assert repo.get("103")["salary_text"] == "$150K/yr"
    assert repo.get("102")["status"] == FILTERED_OUT and repo.get("104")["already_applied"] == 1
    assert any("saved AI Architect - Hooli" in e for e in events)

    again = run_search(_session(page, tmp_path), repo, CRITERIA, limit=10, max_pages=3)
    assert (again.saved, again.known) == (0, 4), "second run opens no job page for known jobs"
    # the job left out only for its workplace is looked at again (another place may allow it), from its card only
    assert again.filtered == {"workplace onsite": 1}


def test_run_search_stops_at_limit(page, tmp_path, make_user):  # noqa: F811
    _site(page)
    ctx, conn = make_user("alice")
    repo = JobsRepo(ctx, conn)
    stats = run_search(_session(page, tmp_path), repo, CRITERIA, limit=1, max_pages=3)
    assert stats.saved == 1 and stats.pages == 1, "enough candidates on page 1: no 'Next' click"
    assert repo.counts() == {DISCOVERED: 1, FILTERED_OUT: 1}
    later = run_search(_session(page, tmp_path), repo, CRITERIA, limit=10, max_pages=3)
    assert later.saved == 2, "jobs not looked at last time are picked up later"


def test_each_place_keeps_only_its_own_workplace_types(make_user, monkeypatch):
    """LinkedIn's remote filter lets hybrid and on-site jobs through: the Canada (remote only) search must leave
    them out, also when only the job page says so, and the Vancouver search may still pick up a Vancouver one."""
    import jobagent.search.run as run_mod

    ctx, conn = make_user("alice")
    repo = JobsRepo(ctx, conn)

    def card(job_id, where, workplace=None):
        return JobCard(
            job_id=job_id,
            url=f"u{job_id}",
            title="Engineer",
            company="Acme",
            location=where,
            workplace_type=workplace,
            easy_apply=True,
        )

    results = {
        "canada": [
            card("1", "Remote, Canada", "remote"),
            card("2", "Toronto, ON", "hybrid"),
            card("3", "Montreal, QC"),
            card("4", "Vancouver, BC"),
        ],
        "vancouver": [card("4", "Vancouver, BC")],
    }
    page_says = {"1": "remote", "3": "onsite", "4": "hybrid"}

    class FakeSearch:
        def __init__(self, session):
            pass

        def open(self, url):
            return results["canada" if "geoId=101174742" in url else "vancouver"]

        def next_page(self):
            return []

    class FakeDetail:
        def __init__(self, session):
            pass

        def read(self, c):
            from jobagent.search.models import JobPosting

            return JobPosting(**{**c.model_dump(), "workplace_type": page_says[c.job_id], "description": "d"})

    monkeypatch.setattr(run_mod, "JobSearchPage", FakeSearch)
    monkeypatch.setattr(run_mod, "JobDetailPage", FakeDetail)

    class Session:
        base_url = "https://www.linkedin.com"

    canada = SearchLocation(name="Canada", geo_id="101174742", workplace_types=["remote"])
    vancouver = SearchLocation(name="Vancouver, BC", geo_id="103366113")
    crit = SearchCriteria(titles=["Engineer"], locations=[canada], workplace_types=["remote", "hybrid", "onsite"])
    stats = run_search(Session(), repo, crit, limit=10, max_pages=1)
    status = {j["job_id"]: j["status"] for j in repo.list()}
    assert status == {"1": DISCOVERED, "2": FILTERED_OUT, "3": FILTERED_OUT, "4": FILTERED_OUT}
    assert stats.saved == 1 and stats.filtered == {"workplace hybrid": 2, "workplace onsite": 1}
    # the Vancouver search (any workplace) still takes the hybrid Vancouver job the Canada search left out
    run_search(Session(), repo, crit.model_copy(update={"locations": [vancouver]}), limit=10, max_pages=1)
    assert {j["job_id"]: j["status"] for j in repo.list()}["4"] == DISCOVERED
