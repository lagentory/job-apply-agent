"""Eval bench (docs/workflow/08-eval-bench.md): frozen test sets, then four suites and one report.

- sets.py       frozen, versioned test sets per module (data/users/<id>/evals/)
- modules.py    each model module on its frozen set, with its metric
- safety.py     pass/fail checks: prompt injection, sensitive questions, approval, invented facts, limits
- retrieval.py  retrieval quality, no model calls
- report.py     the report (Markdown + JSON), the change since the last run, PASS / WARN / FAIL
"""
