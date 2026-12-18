"""EasyApplyModal: LinkedIn's Easy Apply dialog (tech-design 09 §4, 13 §2).

Live structure (2026-12-07): the job page's button aria-label "Easy Apply to this job" opens a native
<dialog data-testid="dialog"> titled "Apply to <company>" with "N/M pages" progress. Footer buttons carry
data-view-name: continue-unify (Next), review-unify (Review), back-unify (Back); the review page has the
Submit button. Closing (aria-label "Dismiss") asks "Save this application?" -> discard-application-confirm-btn.

Every click goes through BrowserSession.click (stop file, pacing, page-state detection). This page object can
never click Submit: `_click_button` refuses any button whose text or data-view-name looks like submitting.
The one exception is `submit(token)`, reached only through the submit gate (apply/submit.py): the token is
issued for the exact review page showing, used once, and checked again right before the click.
After the click it waits for LinkedIn's confirmation ("Your application was sent"); none means FAILED.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from jobagent.apply.submit import SubmitToken, step_hash
from jobagent.browser.forms import FIELDS_JS, ExtractedField, parse_fields

if TYPE_CHECKING:
    from playwright.sync_api import Locator

    from jobagent.browser.session import BrowserSession

_SUBMITTY = re.compile(r"submit|send application", re.I)
_PROGRESS = re.compile(r"(\d+)\s*/\s*(\d+)\s*pages", re.I)
_OPEN_BUTTON = re.compile(r"^Easy Apply", re.I)
NO_EASY_APPLY = "no Easy Apply button on the job page"  # open_node skips these jobs
_SENT = re.compile(r"application (was )?sent|application submitted", re.I)


class SubmitNotAllowedError(RuntimeError):
    """Something tried to click Submit outside the submit gate."""


class EasyApplyError(RuntimeError):
    """The dialog is not where the step loop expects it (no Easy Apply button, no dialog, unknown layout)."""


@dataclass
class StepInfo:
    title: str  # "Contact info", "Resume", "Additional Questions", "Review your application", ...
    page: int | None
    pages: int | None
    buttons: list[str]
    is_review: bool  # a Submit button is showing: the last page


class EasyApplyModal:
    def __init__(self, session: BrowserSession, *, wait_ms: int = 1500):
        self.session = session
        self.page = session.page
        self.wait_ms = wait_ms
        self._token: SubmitToken | None = None

    # ------------------------------------------------------------ locating

    @property
    def dialog(self) -> Locator:
        return self.page.locator('dialog[data-testid="dialog"][open], dialog[open]').first

    def is_open(self) -> bool:
        return self.dialog.count() > 0 and self.dialog.is_visible()

    def open(self, job_url: str) -> StepInfo:
        """Open the job page and click its Easy Apply button. Raises EasyApplyError when there is none."""
        self.session.goto(job_url)
        self.page.wait_for_timeout(self.wait_ms * 2)
        button = self.page.get_by_role("button", name=_OPEN_BUTTON)
        if not button.count():
            text = self.page.locator("main").first.inner_text() if self.page.locator("main").count() else ""
            if re.search(r"\bApplied\b|Application (submitted|sent)", text):
                raise EasyApplyError("already applied")
            if re.search(r"No longer accepting applications", text, re.I):
                raise EasyApplyError(NO_EASY_APPLY + ": the job is closed (no longer accepting applications)")
            raise EasyApplyError(NO_EASY_APPLY + ": apply on the company's site if you want it")
        self.session.click(button.first)
        for _ in range(20):
            if self.is_open():
                self.page.wait_for_timeout(self.wait_ms)
                return self.step()
            self.page.wait_for_timeout(500)
        raise EasyApplyError("the Easy Apply dialog did not open")

    # ------------------------------------------------------------ reading

    def step(self) -> StepInfo:
        if not self.is_open():
            raise EasyApplyError("the Easy Apply dialog is not open")
        text = self.dialog.inner_text()
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        m = _PROGRESS.search(text)
        title = ""
        if lines:
            after = [ln for ln in lines if not ln.startswith("Apply to") and "percent complete" not in ln]
            after = [ln for ln in after if not _PROGRESS.fullmatch(ln)]
            title = after[0].rstrip("*").strip() if after else ""
        buttons = [b.strip() for b in self.dialog.locator("footer button, button").all_inner_texts() if b.strip()]
        views = self.dialog.locator("button[data-view-name]").evaluate_all(
            "bs => bs.map(b => b.getAttribute('data-view-name'))"
        )
        is_review = any(_SUBMITTY.search(b) for b in buttons) or any(_SUBMITTY.search(v or "") for v in views)
        return StepInfo(
            title,
            int(m.group(1)) if m else None,
            int(m.group(2)) if m else None,
            list(dict.fromkeys(buttons)),
            is_review,
        )

    def fields(self) -> list[ExtractedField]:
        return parse_fields(self.dialog.evaluate(FIELDS_JS))

    def errors(self) -> list[ExtractedField]:
        return [f for f in self.fields() if f.error]

    # ------------------------------------------------------------ filling

    def _click_choice(self, target: Locator, ref: str) -> None:
        """A radio or checkbox. Some are styled inputs LinkedIn hides behind their label: click that instead."""
        try:
            target.click(timeout=3000)
            return
        except PlaywrightTimeoutError:
            pass
        label = self.dialog.locator(f'label[for="{ref}"]')
        if label.count() and label.first.is_visible():
            label.first.click()
        else:
            target.evaluate("el => el.click()")  # the page's own click handler, as a person's click would run

    def _by_id(self, element_id: str) -> Locator:
        return self.dialog.locator(f'[id="{element_id}"]')

    def fill(self, f: ExtractedField, value: str) -> None:
        """Write one value. Choices are clicked by option text; never used for Submit."""
        self.session.kill.check()
        if f.type in ("radio", "checkbox", "resume"):
            wanted = [v.strip() for v in (value.split(",") if f.type == "checkbox" else [value])]
            for opt, ref in zip(f.options, f.option_refs, strict=False):
                on = opt in wanted
                item = self.dialog.locator(f'[role=radio]:has([id="{ref}"]), [role=checkbox]:has([id="{ref}"])')
                target = item.first if item.count() else self._by_id(ref).first
                checked = target.get_attribute("aria-checked")
                is_checked = checked == "true" if checked is not None else target.is_checked()
                if on != is_checked and (on or f.type == "checkbox"):
                    self.session.pacer.wait()
                    self._click_choice(target, ref)
            return
        el = self._by_id(f.ref or "").first
        self.session.pacer.wait()
        if f.type == "select":
            el.select_option(label=value)
        elif f.type == "typeahead":
            el.fill("")
            el.type(value, delay=40)
            option = self.page.get_by_role("option").filter(has_text=re.compile(re.escape(value.split(",")[0]), re.I))
            for _ in range(10):
                if option.count():
                    option.first.click()
                    break
                self.page.wait_for_timeout(300)
            else:
                raise EasyApplyError(f"no suggestion matches {value!r} for {f.label!r}")
        else:
            el.fill(value)
        self.page.wait_for_timeout(200)

    def upload(self, path: Path) -> None:
        """Upload a resume through the step's file input (LinkedIn keeps it hidden behind 'Upload resume')."""
        inputs = self.dialog.locator("input[type=file]")
        if inputs.count():
            inputs.first.set_input_files(str(path))
        else:
            button = self.dialog.get_by_role("button", name=re.compile("Upload resume", re.I))
            with self.page.expect_file_chooser() as chooser:
                self.session.click(button.first)
            chooser.value.set_files(str(path))
        self.page.wait_for_timeout(self.wait_ms)

    # ------------------------------------------------------------ moving

    def _click_button(self, button: Locator) -> None:
        attrs = (button.get_attribute("data-view-name") or "", button.get_attribute("aria-label") or "")
        label = " ".join((button.inner_text(), *attrs))
        if _SUBMITTY.search(label):
            raise SubmitNotAllowedError(f"refusing to click {label.strip()!r}: submitting is not allowed here")
        self.session.click(button)
        self.page.wait_for_timeout(self.wait_ms)

    def next(self) -> StepInfo:
        """Click Next or Review (never Submit) and return the step now showing."""
        button = self.dialog.locator('button[data-view-name="continue-unify"], button[data-view-name="review-unify"]')
        if not button.count():
            button = self.dialog.get_by_role("button", name=re.compile(r"^(Next|Review|Continue)\b", re.I))
        if not button.count():
            raise EasyApplyError("no Next or Review button on this step")
        self._click_button(button.first)
        return self.step()

    def discard(self) -> None:
        """Close the dialog and discard the draft (nothing is sent)."""
        if not self.is_open():
            return
        dismiss = self.page.get_by_role("button", name=re.compile("^Dismiss$", re.I))
        if dismiss.count():
            self._click_button(dismiss.first)
        confirm = self.page.locator('button[data-view-name="discard-application-confirm-btn"]')
        if not confirm.count():
            confirm = self.page.get_by_role("button", name=re.compile("^Discard$", re.I))
        if confirm.count():
            self._click_button(confirm.first)

    # ------------------------------------------------------------ submitting (gate only)

    def _review_hash(self, job_id: str) -> str:
        return step_hash(job_id, asdict(self.step()), self.dialog.inner_text())

    def issue_token(self, user_id: str, job_id: str) -> SubmitToken:
        """A one-time token for the review page showing now. Only the submit gate calls this."""
        step = self.step()
        if not step.is_review:
            raise SubmitNotAllowedError("not on the review page: no submit token")
        self._token = SubmitToken(user_id, job_id, self._review_hash(job_id))
        return self._token

    def submit(self, token: SubmitToken, *, timeout_s: float = 20.0) -> bool:
        """Click Submit with a valid token, then wait for LinkedIn's confirmation. True when it says sent.

        Refuses (SubmitNotAllowedError) a token it did not issue, one already used, or one for a page that
        changed since. The token is spent before the click: a failed submit is never retried.
        """
        if token is None or token is not self._token or token.used:
            raise SubmitNotAllowedError("submit needs a fresh token from the submit gate")
        if self._review_hash(token.job_id) != token.step_hash:
            raise SubmitNotAllowedError("the review page changed since the token was issued")
        token.used = True
        self._token = None
        button = self.dialog.locator('button[data-view-name="submit-unify"]')
        if not button.count():
            button = self.dialog.get_by_role("button", name=re.compile(r"^Submit application", re.I))
        if not button.count():
            raise EasyApplyError("no Submit button on the review page")
        self.session.click(button.first)
        return self.wait_for_confirmation(timeout_s)

    def wait_for_confirmation(self, timeout_s: float) -> bool:
        waited = 0.0
        while waited <= timeout_s:
            texts = [self.page.locator("dialog[open]").all_inner_texts(), self.page.locator("main").all_inner_texts()]
            if any(_SENT.search(t) for group in texts for t in group):
                return True
            self.page.wait_for_timeout(500)
            waited += 0.5
        return False

    def close_confirmation(self) -> None:
        """Close the "application sent" dialog (Done or Dismiss); best effort, nothing is sent."""
        for name in ("^Done$", "^Dismiss$"):
            b = self.page.get_by_role("button", name=re.compile(name, re.I))
            if b.count():
                self._click_button(b.first)
                return
