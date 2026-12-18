"""Importing this package registers every module in programs.base.REGISTRY."""

from jobagent.programs import (  # noqa: F401
    answer_synthesizer,
    matcher,
    profile_normalizer,
    question_classifier,
    resume_parser,
    tailor,
    toy,
)
