"""ProfileNormalizer: text of the user's own LinkedIn profile -> ParsedResume (tech-design 07 §7).

Same output schema as the resume parser, so the merger has one input type. Runs on `profile sync`;
code verifies every fact against the scraped text afterwards.
"""

from __future__ import annotations

import dspy

from jobagent.profile.schema import ParsedResume
from jobagent.programs.base import ModuleSpec, register
from jobagent.programs.resume_parser import resume_metric


class NormalizeLinkedIn(dspy.Signature):
    """Convert the visible text of a person's own LinkedIn profile into the structured profile schema.
    The text has sections marked '## TOP', '## EXPERIENCE', '## EDUCATION', '## SKILLS', and so on.
    Rules:
    - Copy text verbatim: names, employers, titles, dates, degrees, descriptions and numbers exactly as written.
      Do not reword, summarize, translate, correct or add anything.
    - TOP: first line is the name; a pronoun line ('He/Him') is not the headline; the next line is the headline,
      then the location (put it in contact.location). The About text goes into `summary`, one item per paragraph.
    - EXPERIENCE: one entry per role, newest first. Dates as written ('Nov 2025', 'Present'); drop durations
      ('· 1 yr 2 mos'). A company line may end with an employment type ('Fenwei/Sxcoal · Contract Full-time'):
      company is the part before ' · '. A location line may end with a workplace type ('· Remote'): location is
      the part before ' · '. When several roles are grouped under one company (company name, total duration,
      then each role's title and dates), give every role that company and the group's location.
      Description lines starting with '•', '-', '○' or a number go into `bullets` (marker dropped); other
      description sentences go into `summary`. A skills line ('C#, Angular and +3 skills',
      'Skills: C#, .NET Framework, +13 skills') goes into that role's `skills` with only the named items.
    - SKILLS: put each skill name in `skills`. Lines under a skill such as 'Senior DevOps Developer at Fortinet',
      '2 experiences at X and 1 other company' or '1 endorsement' are associations, not skills: skip them.
    - LICENSES/CERTIFICATIONS -> `certifications`. COURSES go into other_sections['Courses'] (course names only;
      skip 'Associated with ...' and 'External' lines). PROJECTS, VOLUNTEERING -> `activities`.
      LANGUAGES -> `languages` (name only). HONORS -> other_sections['Honors & awards'].
    - Leave a field empty or null when the profile does not state it. Never guess."""

    profile_text: str = dspy.InputField(desc="Visible text of the LinkedIn profile, by section")
    resume: ParsedResume = dspy.OutputField(desc="The profile in the shared schema")


PROFILE_NORMALIZER = register(
    ModuleSpec(
        name="profile_normalizer",
        role="judge",
        output_field="resume",
        output_model=ParsedResume,
        input_fields=("profile_text",),
        build=lambda: dspy.Predict(NormalizeLinkedIn),
        metric=resume_metric,
        description="LinkedIn profile text -> structured profile (verbatim copy, no invention)",
        max_demos=0,  # inputs are a whole profile; demos would multiply prompt size
    )
)
