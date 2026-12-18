"""Form fields of one Easy Apply step (tech-design 09 §5), read from LinkedIn's dialog markup.

Live structure (2026-12-07): a native <dialog data-testid="dialog">. Text-like inputs carry the question in
aria-label (or a <label for>); questions with choices are <fieldset role="radiogroup"> holding [role=radio]
items (aria-checked, option text in a <p>); the question text is the <p> before the fieldset; a validation
message is a <p> after the field ("This field is required") or inside the input's "-info" helper ("Invalid
input"). The resume step is a radiogroup of uploaded documents plus an "Upload resume" button.

The JavaScript only collects facts; turning them into ExtractedField is plain Python, tested offline.
"""

from __future__ import annotations

import calendar
import hashlib
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from jobagent.qa.types import FormField

ExtractedType = Literal["text", "number", "textarea", "select", "radio", "checkbox", "typeahead", "resume", "file"]

_NUMERIC_LABEL = re.compile(r"^\s*(how many|number of|years of)\b|\byears\b.*\?\s*$|\bin years\b", re.I)
_CONSENT = re.compile(r"\b(i agree|agree to|consent|terms|privacy|acknowledge|certify|attest)\b", re.I)


@dataclass
class ExtractedField:
    field_id: str  # stable within the step: hash of type + label + index
    label: str
    type: ExtractedType
    options: list[str] = field(default_factory=list)
    required: bool = False
    current_value: str | None = None
    error: str | None = None
    # How to reach it again in the page: element ids (input / select) or, for choices, one id per option.
    ref: str | None = None
    option_refs: list[str] = field(default_factory=list)

    @property
    def is_consent(self) -> bool:
        return self.type == "checkbox" and bool(_CONSENT.search(self.label))

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def clean_label(text: str | None) -> tuple[str, bool]:
    """'Email address*' -> ('Email address', True)."""
    text = re.sub(r"\s+", " ", (text or "")).strip()
    required = text.endswith("*")
    return text.rstrip("*").strip(), required


def _fid(kind: str, label: str, index: int) -> str:
    return hashlib.sha1(f"{kind}|{label}|{index}".encode()).hexdigest()[:12]


_MONTHS = {m.lower() for m in calendar.month_name if m} | {m.lower() for m in calendar.month_abbr if m}


def _date_part(label: str, options: list[str]) -> str:
    """Month and year dropdowns side by side share one label ("Dates attended: From"): say which is which."""
    real = [o.strip().lower() for o in options]
    if not label or len(real) < 3 or re.search(r"(month|year)", label, re.I):
        return label
    if sum(o in _MONTHS for o in real) >= 10:
        return f"{label} (month)"
    if sum(bool(re.fullmatch(r"(19|20)\d\d", o)) for o in real) >= len(real) - 2:
        return f"{label} (year)"
    return label


def parse_fields(raw: list[dict[str, Any]]) -> list[ExtractedField]:
    """Raw facts from FIELDS_JS -> fields, in page order."""
    out: list[ExtractedField] = []
    for i, r in enumerate(raw):
        label, star = clean_label(r.get("label"))
        kind = r.get("kind")
        required = bool(r.get("required")) or star
        error = (r.get("error") or "").strip() or None
        if kind == "choice":
            options = [o.strip() for o in r.get("options", [])]
            checked = [o for o, c in zip(options, r.get("checked", []), strict=False) if c]
            ftype: ExtractedType = "resume" if r.get("resume") else ("checkbox" if r.get("multi") else "radio")
            out.append(
                ExtractedField(
                    _fid(ftype, label, i),
                    label or ("Resume" if ftype == "resume" else ""),
                    ftype,
                    options,
                    required,
                    ", ".join(checked) or None,
                    error,
                    None,
                    list(r.get("option_refs", [])),
                )
            )
            continue
        tag, itype = (r.get("tag") or "").lower(), (r.get("type") or "").lower()
        if tag == "select":
            options = [o for o in r.get("options", []) if o.strip()]
            ftype = "select"
            label = _date_part(label, options)
            if options and options[0].strip().lower() in ("month", "year"):  # the placeholder, not a choice
                options = options[1:]
        elif itype == "file":
            ftype, options = "file", []
        elif r.get("combobox"):
            ftype, options = "typeahead", []
        elif tag == "textarea":
            ftype, options = "textarea", []
        elif itype == "number" or _NUMERIC_LABEL.search(label):
            ftype, options = "number", []
        else:
            ftype, options = "text", []
        value = (r.get("value") or "").strip() or None
        if r.get("entry") and label:
            label = f"{label} — {r['entry']}"
        out.append(
            ExtractedField(_fid(ftype, label, i), label, ftype, options, required, value, error, r.get("ref"), [])
        )
    return out


def to_form_field(f: ExtractedField) -> FormField:
    """The question-answering view of a field (typeahead is answered as text)."""
    ftype = {"typeahead": "text", "resume": "radio", "file": "text"}.get(f.type, f.type)
    return FormField(f.label, ftype, tuple(f.options), f.required)  # type: ignore[arg-type]


# Collects every field in the dialog's current step. Runs in the page; `root` is the dialog element.
# The page script below has long lines.
# ruff: noqa: E501
FIELDS_JS = r"""(root) => {
  const text = (e) => (e ? (e.innerText || e.textContent || '') : '').replace(/\s+/g, ' ').trim();
  const byId = (id) => id ? root.querySelector('[id="' + id + '"]') : null;
  const prevAt = (el, levels) => {  // the nearest non-empty question text before a field, and where it sits
    let e = el;
    for (let up = 0; e && e !== root && up < levels; up++, e = e.parentElement) {
      let s = e.previousElementSibling;
      while (s) { if ((s.tagName === 'P' || s.tagName === 'LABEL' || s.tagName === 'LEGEND') && text(s)) return {t: text(s), at: e};
                  if (s.querySelector && !s.querySelector('input, select, textarea')) { const p = [...s.querySelectorAll('p, label')].find(x => text(x)); if (p) return {t: text(p), at: e}; }
                  s = s.previousElementSibling; }
    }
    return {t: '', at: null};
  };
  const prevP = (el) => prevAt(el, 4).t;
  // A short label ("From", "To") under a heading ("Dates attended"): "Dates attended: From".
  const withHeading = (el) => {
    const near = prevAt(el, 5);
    if (!near.t || near.t.length > 12 || !near.at) return near.t;
    const outer = prevAt(near.at.parentElement, 3).t;
    return outer && outer.length <= 60 ? outer + ': ' + near.t : near.t;
  };
  // An entry being edited (education, experience): its school or company, so answers stay per entry.
  const entryOf = (el) => {
    for (let e = el.parentElement; e && e !== root; e = e.parentElement) {
      const key = e.querySelector('input[aria-label="School"], input[aria-label="Company"], input[aria-label="Company name"]');
      if (!key) continue;
      if (key === el) return '';
      const more = e.querySelector('input[aria-label="Degree"], input[aria-label="Title"], input[aria-label="Job title"]');
      return [key, more].filter(i => i && i !== el).map(i => (i.value || '').trim()).filter(Boolean).join(', ');
    }
    return '';
  };
  const errorAfter = (el) => {      // a <p> right after the field block, or a non-live <p> in the helper
    const helper = el.id ? byId(el.id + '-info') : null;
    if (helper) { for (const p of helper.querySelectorAll('p')) if (!p.hasAttribute('aria-live')) return text(p); }
    const described = el.getAttribute('aria-describedby');
    for (const id of (described || '').split(' ')) {
      const d = byId(id);
      if (!d) continue;
      const helperP = d.tagName === 'P' && !d.hasAttribute('aria-live') && !!d.closest('[data-testid$="helper-text"]');
      if (id.startsWith('error') || helperP) { const t = text(d); if (t) return t; }
    }
    let s = el.nextElementSibling;
    while (s) { if (s.tagName === 'P') return text(s); s = s.nextElementSibling; }
    return '';
  };
  // The visible question next to a choice group ends with "*" when required (the aria-label has no star).
  const starred = (g) => [...((g.parentElement || g).children)].some(c => c.tagName === 'P' && /\*\s*$/.test(text(c)));
  const out = [];
  const groups = [...root.querySelectorAll('fieldset, [role=radiogroup], [role=group]')]
    .filter(g => g.querySelector('[role=radio], [role=checkbox], input[type=radio], input[type=checkbox]'))
    .filter((g, i, all) => !all.some((o, j) => j !== i && o !== g && o.contains(g)));
  const seen = new Set();
  for (const g of groups) {
    let items = [...g.querySelectorAll('[role=radio], [role=checkbox]')];
    if (!items.length) items = [...g.querySelectorAll('input[type=radio], input[type=checkbox]')];
    items.forEach(it => it.querySelectorAll('input').forEach(i => seen.add(i)));
    g.querySelectorAll('input').forEach(i => seen.add(i));
    const resume = !!g.querySelector('[data-view-name="choose-document"], #easyApplyUploadedResumeRef');
    const choiceText = (it) => {
      const own = [...it.querySelectorAll('p, span, label')].map(text).filter(Boolean)[0];
      if (own) return own;
      const forLabel = it.id ? text(root.querySelector('label[for="' + it.id + '"]')) : '';
      if (forLabel) return forLabel;
      // A bare <input> whose visible text sits beside it (<div><input><label/></div><div><p>Yes</p></div>), and
      // whose aria-label is the question: climb while the block holds only this choice and read its text.
      for (let e = it.parentElement; e && e !== g; e = e.parentElement) {
        if (e.querySelectorAll('input[type=radio], input[type=checkbox], [role=radio], [role=checkbox]').length > 1) break;
        const t = text(e);
        if (t) return t;
      }
      return it.getAttribute('aria-label') || text(it);
    };
    const options = items.map(choiceText);
    const checked = items.map(it => it.getAttribute('aria-checked') === 'true' || !!(it.querySelector('input:checked') || it.checked));
    const refs = items.map(it => (it.querySelector('input') || it).id || '');
    const legend = g.querySelector('legend');
    // Every choice carrying the same aria-label (not its own text): that is the question itself.
    const arias = [...new Set(items.map(it => (it.getAttribute('aria-label') || '').trim()))];
    const shared = arias.length === 1 && arias[0] && !options.includes(arias[0]) ? arias[0] : '';
    let label = legend ? text(legend) : (shared || prevP(g));
    if (!label && items[0] && !resume) label = items[0].getAttribute('aria-label') || '';
    out.push({_el: g, kind: 'choice', label, options, checked, option_refs: refs, resume,
              multi: items.some(it => it.getAttribute('role') === 'checkbox' || (it.type || '') === 'checkbox'),
              required: g.getAttribute('aria-required') === 'true' || starred(g), error: errorAfter(g)});
  }
  for (const el of root.querySelectorAll('input, select, textarea')) {
    if (seen.has(el)) continue;
    const type = (el.getAttribute('type') || '').toLowerCase();
    if (['hidden', 'radio', 'checkbox', 'submit', 'button'].includes(type)) continue;
    if (type !== 'file' && el.offsetParent === null && getComputedStyle(el).display === 'none') continue;
    const forLabel = el.id ? root.querySelector('label[for="' + el.id + '"]') : null;
    const label = el.getAttribute('aria-label') || text(forLabel) || (el.tagName === 'SELECT' ? withHeading(el) : prevP(el));
    const sel = el.tagName === 'SELECT' ? el.options[el.selectedIndex] : null;
    out.push({_el: el, kind: 'input', tag: el.tagName, type, ref: el.id || '', label, entry: entryOf(el),
              value: el.tagName === 'SELECT' ? (sel && sel.value ? text(sel) : '') : (el.value || ''),
              options: el.tagName === 'SELECT' ? [...el.options].filter(o => !o.hidden && !o.disabled).map(text) : [],
              combobox: el.getAttribute('role') === 'combobox' || !!el.getAttribute('aria-autocomplete'),
              required: el.required || el.getAttribute('aria-required') === 'true',
              error: errorAfter(el)});
  }
  out.sort((a, b) => (a._el.compareDocumentPosition(b._el) & Node.DOCUMENT_POSITION_FOLLOWING) ? -1 : 1);
  out.forEach(o => delete o._el);
  return out;
}"""
