from __future__ import annotations

import json
from pathlib import Path

from jobagent.memory.repos import ExampleRow, ExamplesRepo, ProgramsRepo, RunsRepo
from jobagent.optimize import harness
from jobagent.optimize.harness import EvalResult, choose_optimizer, gate, optimize, split
from jobagent.programs.base import run_module
from tests.conftest import category_answers, metered_dummy

FIXTURE = Path(__file__).parent / "fixtures" / "toy_question_category.jsonl"


def _import_fixture(ctx, conn) -> dict[str, str]:
    repo, gold = ExamplesRepo(ctx, conn), {}
    for line in FIXTURE.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        repo.add("toy_question_category", row["inputs"], row["gold"], "seed")
        gold[row["inputs"]["question"]] = row["gold"]["category"]
    return gold


def _rows(n: int) -> list[ExampleRow]:
    return [ExampleRow(f"id{i}", "m", {}, {}, "seed", None) for i in range(n)]


def test_split_is_deterministic_and_keeps_both_sides() -> None:
    rows = _rows(10)
    t1, d1 = split(rows, 0.3)
    t2, d2 = split(list(reversed(rows)), 0.3)
    assert {r.id for r in d1} == {r.id for r in d2} and len(d1) == 3 and len(t1) == 7
    t, d = split(_rows(2), 0.3)
    assert len(t) == 1 and len(d) == 1
    assert split(_rows(1), 0.3) == (_rows(1), [])


def test_split_respects_pinned_rows() -> None:
    rows = _rows(4) + [ExampleRow("pin", "m", {}, {}, "seed", "dev")]
    _, dev = split(rows, 0.2)
    assert [r.id for r in dev] == ["pin"]


def test_optimizer_ladder() -> None:
    assert choose_optimizer(0) is None
    assert choose_optimizer(3) == "labeled_fewshot"
    assert choose_optimizer(10) == "bootstrap_fewshot"
    assert choose_optimizer(25) == "miprov2"


def test_gate_rules() -> None:
    base = EvalResult(0.5, 1.0, 4)
    assert gate(EvalResult(0.75, 1.0, 4), base, False)[0]
    assert not gate(EvalResult(0.5, 1.0, 4), base, False)[0]  # equal is not better
    assert not gate(EvalResult(0.9, 0.5, 4), base, False)[0]  # too many invalid outputs
    assert not gate(EvalResult(0.9, 1.0, 0), base, False)[0]  # nothing to compare on
    assert not gate(EvalResult(0.9, 1.0, 4), base, True)[0]  # budget exceeded


def test_optimize_refuses_program_that_does_not_beat_baseline(make_user) -> None:
    """Exit criterion: runs end to end and does not activate a program that isn't better on dev."""
    ctx, conn = make_user("alice")
    gold = _import_fixture(ctx, conn)
    # Same answers with or without demos -> candidate can only tie the baseline.
    lm = metered_dummy(category_answers({q: "sensitive" for q in gold}))
    report = optimize(ctx, conn, "toy_question_category", task_lm=lm, teacher_lm=metered_dummy({}))

    assert report.optimizer == "bootstrap_fewshot" and report.n_dev == 4 and report.n_train == 8
    assert report.candidate is not None and report.candidate.score == report.baseline.score
    assert not report.activated and "does not beat" in report.reason
    assert Path(report.path).is_file()  # saved for inspection
    programs = ProgramsRepo(ctx, conn)
    assert programs.active("toy_question_category", lm.model) is None  # nothing activated
    assert [p.active for p in programs.list()] == [False]
    assert RunsRepo(ctx, conn).get(report.run_id)["status"] == "rejected"


def test_optimize_activates_better_program_and_run_module_uses_it(make_user, monkeypatch) -> None:
    ctx, conn = make_user("alice")
    gold = _import_fixture(ctx, conn)
    lm = metered_dummy(category_answers(gold))
    scores = iter([EvalResult(0.5, 1.0, 4), EvalResult(1.0, 1.0, 4)])  # baseline, candidate
    monkeypatch.setattr(harness, "evaluate", lambda *a, **k: next(scores))

    report = optimize(
        ctx, conn, "toy_question_category", optimizer="labeled_fewshot", task_lm=lm, teacher_lm=metered_dummy({})
    )
    assert report.activated and report.version == 1
    assert RunsRepo(ctx, conn).get(report.run_id)["status"] == "activated"

    res = run_module(ctx, conn, "toy_question_category", lm=lm, question="When can you start?")
    assert res.program_version == 1 and res.value.category == "preference"


def test_optimize_with_no_examples_keeps_baseline(make_user) -> None:
    ctx, conn = make_user("alice")
    report = optimize(ctx, conn, "toy_question_category", task_lm=metered_dummy({}), teacher_lm=metered_dummy({}))
    assert report.optimizer is None and not report.activated and "baseline" in report.reason
    assert ProgramsRepo(ctx, conn).list() == []


def test_instruction_only_modules_always_use_instruction_search() -> None:
    assert choose_optimizer(3, demos_allowed=False) == "miprov2"
    assert choose_optimizer(0, demos_allowed=False) is None
    from jobagent.programs.base import get_spec

    assert get_spec("answer_synthesizer").max_demos == 0


def test_matcher_demos_point_to_the_profile_instead_of_repeating_it(tmp_path) -> None:
    """Each worked example used to carry a full copy of the profile (about 70% of every Matcher call)."""
    import dspy

    import jobagent.programs.matcher  # noqa: F401  (registers the spec)
    from jobagent.programs.base import SHARED_NOTE, compact_demos, get_spec

    spec = get_spec("matcher")
    assert spec.demo_shared_fields == ("profile",)
    program = spec.build()
    big = "x" * 14000
    program.predictors()[0].demos = [
        dspy.Example(profile=big, preferences="Vancouver", job=f"job {i}", result="{}") for i in range(3)
    ]
    path = tmp_path / "v9.json"
    program.save(str(path))  # an older program, saved with full profiles
    loaded = spec.build()
    loaded.load(str(path))
    compact_demos(spec, loaded)
    demos = loaded.predictors()[0].demos
    assert [d["profile"] for d in demos] == [SHARED_NOTE] * 3
    assert [d["job"] for d in demos] == ["job 0", "job 1", "job 2"]  # the job and decision stay
    assert compact_demos(spec, loaded) is loaded  # safe to run twice
