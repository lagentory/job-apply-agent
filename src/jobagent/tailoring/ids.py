"""Stable ids for every selectable profile item (tech-design 12 §3).

s<i>          summary paragraph i
exp<i>        role i (header: title, company, dates; never rewritten)
exp<i>.b<j>   bullet j of role i
skill<k>      general skill k
The model sees the text with ids and answers with ids only, so structure always comes from profile.json.
"""

from __future__ import annotations

import json
import re

from jobagent.profile.schema import Profile

_ID = re.compile(r"^(s\d+|exp\d+|exp\d+\.b\d+|skill\d+)$")


def item_texts(profile: Profile) -> dict[str, str]:
    out: dict[str, str] = {}
    for i, para in enumerate(profile.summary):
        out[f"s{i}"] = para
    for i, e in enumerate(profile.experience):
        out[f"exp{i}"] = " | ".join(x for x in (e.title, e.company, e.location, e.start, e.end) if x)
        for j, b in enumerate(e.bullets):
            out[f"exp{i}.b{j}"] = b
    for k, s in enumerate(profile.skills):
        out[f"skill{k}"] = s
    return out


def role_of(item_id: str) -> str | None:
    """'exp2.b3' -> 'exp2'."""
    m = re.match(r"^(exp\d+)\.b\d+$", item_id)
    return m.group(1) if m else None


def is_id(text: str) -> bool:
    return bool(_ID.match(text))


def profile_with_ids(profile: Profile) -> str:
    """The profile as the tailor modules see it: JSON with an id on every item."""
    doc = {
        "headline": profile.headline,
        "summary": [{"id": f"s{i}", "text": p} for i, p in enumerate(profile.summary)],
        "experience": [
            {
                "id": f"exp{i}",
                "title": e.title,
                "company": e.company,
                "dates": f"{e.start or ''} - {e.end or ''}".strip(" -"),
                "summary": e.summary,
                "skills": e.skills,
                "bullets": [{"id": f"exp{i}.b{j}", "text": b} for j, b in enumerate(e.bullets)],
            }
            for i, e in enumerate(profile.experience)
        ],
        "skills": [{"id": f"skill{k}", "text": s} for k, s in enumerate(profile.skills)],
        "education": [x.model_dump(exclude={"sources"}) for x in profile.education],
        "certifications": profile.certifications,
    }
    return json.dumps(doc, ensure_ascii=False)
