"""LinkedIn's job tracker (My Jobs -> Applied): jobs you applied to, by the agent or by hand.

Read only. Used before each apply run so a job you applied to yourself is marked APPLIED_ELSEWHERE ("applied by
you") instead of being prepared, asked about or sent again.
"""

from __future__ import annotations

import re

from jobagent.browser.session import BrowserSession

APPLIED_PATH = "/jobs-tracker/?stage=applied"
_JOB = re.compile(r"/jobs/view/(\d+)")


def applied_job_ids(session: BrowserSession, *, max_pages: int = 5, wait_ms: int = 2500) -> list[str]:
    """Job ids on the Applied tab, newest first, from up to `max_pages` pages (10 per page)."""
    page = session.page
    session.goto(session.base_url + APPLIED_PATH)
    page.wait_for_timeout(wait_ms)
    ids: list[str] = []
    for _ in range(max_pages):
        hrefs = page.eval_on_selector_all("a[href*='/jobs/view/']", "as => as.map(a => a.getAttribute('href'))")
        fresh = [m.group(1) for h in hrefs if h and (m := _JOB.search(h))]
        new = [i for i in dict.fromkeys(fresh) if i not in ids]
        ids += new
        nxt = page.get_by_role("button", name=re.compile(r"^Next$", re.I))
        if not new or not nxt.count() or not nxt.first.is_enabled():
            break
        session.click(nxt.first)
        page.wait_for_timeout(wait_ms)
    return ids
