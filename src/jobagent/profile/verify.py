"""Code checks of a parsed resume against its source text (no LLM).

Two questions: did the model invent or reword anything (every extracted string must
appear in the text), and did it drop anything (every substantial text line must be
covered by some extracted string)?
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from jobagent.profile.schema import ParsedResume

# Typographic characters count as their plain forms; the resume PDF writes the plain ones when no Unicode font is
# found (the core font has Latin-1 only), so both sides must agree.
_TRANSLATE = str.maketrans(
    {
        "‘": "'",
        "’": "'",
        "“": '"',
        "”": '"',
        "–": "-",
        "—": "-",
        "−": "-",
        "•": " ",
        "·": " ",
        "…": "...",
        "\u00a0": " ",
        "\t": " ",
    }
)


def norm(text: str) -> str:
    text = text.translate(_TRANSLATE).lower()
    text = re.sub(r"^\s*[-*]\s+", "", text)
    return re.sub(r"\s+", " ", text).strip()


@dataclass
class VerifyReport:
    not_in_text: list[str] = field(default_factory=list)  # possibly invented or reworded
    missed_lines: list[str] = field(default_factory=list)  # possibly dropped
    checked: int = 0

    @property
    def ok(self) -> bool:
        return not self.not_in_text and not self.missed_lines


def _facts(p: ParsedResume) -> list[tuple[str, str]]:
    """(pointer, value) for every fact that must appear verbatim."""
    out: list[tuple[str, str]] = [("name", p.name)]
    c = p.contact
    out += [
        (f"contact.{k}", v)
        for k in ("email", "phone", "location", "linkedin_url", "work_status")
        if (v := getattr(c, k))
    ]
    out += [(f"contact.other_urls[{i}]", u) for i, u in enumerate(c.other_urls)]
    if p.headline:
        out.append(("headline", p.headline))
    for i, s in enumerate(p.summary):
        out.append((f"summary[{i}]", s))
    for i, e in enumerate(p.experience):
        base = f"experience[{i}]"
        out += [(f"{base}.company", e.company), (f"{base}.title", e.title)]
        out += [(f"{base}.{k}", v) for k in ("location", "start", "end", "summary") if (v := getattr(e, k))]
        out += [(f"{base}.bullets[{j}]", b) for j, b in enumerate(e.bullets)]
    for i, ed in enumerate(p.education):
        out.append((f"education[{i}].school", ed.school))
        out += [(f"education[{i}].{k}", v) for k in ("degree", "start", "end") if (v := getattr(ed, k))]
    for i, a in enumerate(p.activities):
        out.append((f"activities[{i}].organization", a.organization))
        out += [(f"activities[{i}].{k}", v) for k in ("role", "start", "end", "description") if (v := getattr(a, k))]
    out += [(f"certifications[{i}]", c) for i, c in enumerate(p.certifications)]
    out += [(f"languages[{i}]", c) for i, c in enumerate(p.languages)]
    return out


def verify_resume(parsed: ParsedResume, text: str, min_line: int = 25) -> VerifyReport:
    report = VerifyReport()
    source = norm(text)
    facts = _facts(parsed)
    for pointer, value in facts:
        report.checked += 1
        if norm(value) not in source:
            report.not_in_text.append(f"{pointer}: {value}")

    covered = [norm(v) for _, v in facts]
    covered += [norm(s) for e in parsed.experience for s in e.skills]
    covered += [norm(s) for s in parsed.skills]
    covered += [norm(x) for lines in parsed.other_sections.values() for x in lines]
    covered = sorted({c for c in covered if c}, key=len, reverse=True)
    blob = "\n".join(covered)
    for line in text.splitlines():
        n = norm(line)
        if len(n) < min_line or n in blob:
            continue
        residual = re.sub(r"^[a-z ]{2,30}:", "", n)  # a leading label such as "technical skills:"
        for c in covered:
            if c in residual:
                residual = residual.replace(c, " ")
        if len(re.sub(r"[^a-z0-9]", "", residual)) >= 12:
            report.missed_lines.append(line.strip())
    return report
