"""Code fact check for rewritten text (tech-design 12 §5). Runs before any model check; failures are reverted.

numbers   every number, percentage or amount in the rewrite appears in its sources
names     every name-like token (capitalized mid-sentence, mixed case, digits, or tech punctuation such as C#,
          Node.js, CI/CD) appears somewhere in the profile
length    at most `length_factor` x the total length of its sources
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from jobagent.profile.schema import Profile

_NUMBER = re.compile(r"(?<![A-Za-z])[$€£]?\d[\d,]*(?:\.\d+)?\s*(?:%|[kKmMbB]\b|\+)?")
_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9+#./&-]*[A-Za-z0-9+#]|[A-Za-z]")
# Capitalized words that are ordinary English at any position; never treated as names.
_COMMON = {
    "i",
    "a",
    "an",
    "the",
    "and",
    "or",
    "for",
    "with",
    "to",
    "of",
    "in",
    "on",
    "at",
    "by",
    "from",
    "as",
    "via",
    "led",
    "built",
    "designed",
    "developed",
    "delivered",
    "drove",
    "owned",
    "created",
    "launched",
    "improved",
    "reduced",
    "increased",
    "managed",
    "mentored",
    "architected",
    "implemented",
    "migrated",
    "scaled",
    "shipped",
    "partnered",
    "collaborated",
    "established",
    "introduced",
    "automated",
    "optimized",
    "streamlined",
    "defined",
    "senior",
    "staff",
    "principal",
    "lead",
    "engineer",
    "engineering",
    "architect",
    "software",
    "team",
    "teams",
    "platform",
    "platforms",
    "data",
    "systems",
    "system",
    "services",
    "service",
    "product",
    "products",
}


def _num_key(text: str) -> str:
    return re.sub(r"[\s,]", "", text).lower().rstrip("+")


def numbers_in(text: str) -> set[str]:
    return {_num_key(m.group(0)) for m in _NUMBER.finditer(text) if any(c.isdigit() for c in m.group(0))}


def _name_like(tok: str, first_in_sentence: bool) -> bool:
    if len(tok) < 2 or tok.lower() in _COMMON:
        return False
    if re.search(r"[0-9+#./&]", tok) or any(c.isupper() for c in tok[1:]):
        return True  # C#, Node.js, CI/CD, GraphQL, AWS, S3
    return tok[0].isupper() and not first_in_sentence


def names_in(text: str) -> set[str]:
    out: set[str] = set()
    for sentence in re.split(r"(?<=[.!?;:])\s+|\n", text):
        for i, m in enumerate(_TOKEN.finditer(sentence)):
            tok = m.group(0).rstrip(".")
            if _name_like(tok, i == 0):
                out.add(tok)
    return out


def profile_vocabulary(profile: Profile) -> str:
    """All profile text, lower-cased, for 'does this name appear anywhere' checks."""
    parts: list[str] = [
        profile.name,
        profile.headline or "",
        *profile.summary,
        *profile.skills,
        *profile.certifications,
        *profile.languages,
        profile.contact.location or "",
    ]
    for e in profile.experience:
        parts += [e.company, e.title, e.location or "", e.summary or "", *e.bullets, *e.skills]
    for ed in profile.education:
        parts += [ed.school, ed.degree or ""]
    for a in profile.activities:
        parts += [a.organization, a.role or "", a.description or ""]
    for lines in profile.other_sections.values():
        parts += lines
    return " " + " ".join(parts).lower() + " "


def _in_vocab(name: str, vocab: str) -> bool:
    n = name.lower()
    if re.search(rf"(?<![a-z0-9]){re.escape(n)}(?![a-z0-9])", vocab):
        return True
    return n.endswith("s") and re.search(rf"(?<![a-z0-9]){re.escape(n[:-1])}(?![a-z0-9])", vocab) is not None


@dataclass
class CheckResult:
    ok: bool
    problems: list[str] = field(default_factory=list)


def check_rewrite(rewrite: str, sources: list[str], vocab: str, *, length_factor: float = 1.3) -> CheckResult:
    problems: list[str] = []
    if not rewrite.strip():
        return CheckResult(False, ["empty"])
    src = " ".join(sources)
    extra_numbers = numbers_in(rewrite) - numbers_in(src)
    if extra_numbers:
        problems.append(f"numbers not in the sources: {', '.join(sorted(extra_numbers))}")
    unknown = sorted(n for n in names_in(rewrite) if not _in_vocab(n, vocab))
    if unknown:
        problems.append(f"names not in your profile: {', '.join(unknown)}")
    limit = max(len(src) * length_factor, 60)
    if len(rewrite) > limit:
        problems.append(f"too long ({len(rewrite)} > {int(limit)} characters)")
    return CheckResult(not problems, problems)
