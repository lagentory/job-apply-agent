"""`jobagent` command line. Every command runs as one user (`--user`, default 'default')."""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from jobagent.app import build_qa, open_services
from jobagent.browser.guards import BrowserBlocked as BrowserBlockedError
from jobagent.config import DEFAULT_USER, ConfigError, validate_user_id
from jobagent.core.user_context import create_user_files, load_user_context
from jobagent.llm.roles import build_lm, check_roles
from jobagent.memory.repos import ExamplesRepo, ProgramsRepo, UsersRepo
from jobagent.optimize.harness import eval_active, optimize
from jobagent.profile.store import (
    approve_profile,
    load_profile,
    parse_resume,
    rebuild_profile,
    save_import,
    save_profile,
)
from jobagent.programs.base import REGISTRY, NeedsReviewError, get_spec, load_program, run_module

app = typer.Typer(help="LinkedIn job search & Easy Apply agent: you approve every application.", no_args_is_help=True)
user_app = typer.Typer(help="Manage users (export, delete, list).", no_args_is_help=True)
examples_app = typer.Typer(help="Training/eval examples for prompt optimization.", no_args_is_help=True)
programs_app = typer.Typer(help="Compiled (optimized) programs.", no_args_is_help=True)
prompts_app = typer.Typer(help="Inspect prompts.", no_args_is_help=True)
config_app = typer.Typer(help="Check configuration.", no_args_is_help=True)
answers_app = typer.Typer(help="Your answer memory: draft, import, list, delete.", no_args_is_help=True)
profile_app = typer.Typer(help="Your profile: import a resume, sync LinkedIn, show, approve.", no_args_is_help=True)
resume_app = typer.Typer(help="Your resume rendered from profile.json (ATS-friendly DOCX + PDF).", no_args_is_help=True)
jobs_app = typer.Typer(help="Jobs found by search.", no_args_is_help=True)
label_app = typer.Typer(help="Label jobs apply/review/skip to teach the Matcher.", no_args_is_help=True)
questions_app = typer.Typer(help="Questions waiting for your answer.", no_args_is_help=True)
notify_app = typer.Typer(help="Notifications: toast, ntfy, Telegram.", no_args_is_help=True)
review_app = typer.Typer(help="Review the Matcher's decisions and prepared applications.", no_args_is_help=True)
schedule_app = typer.Typer(help="The daily run's schedule (run by `jobagent worker`).", no_args_is_help=True)
tailored_app = typer.Typer(help="Tailored resumes: show the changes, rate them.", no_args_is_help=True)
browser_app = typer.Typer(help="Your LinkedIn browser session: sign in once, check it.", no_args_is_help=True)
bench_app = typer.Typer(help="Eval bench: frozen test sets, module scores, safety, retrieval.", no_args_is_help=True)
for sub, name in (
    (browser_app, "browser"),
    (jobs_app, "jobs"),
    (label_app, "label"),
    (review_app, "review"),
    (questions_app, "questions"),
    (notify_app, "notify"),
    (tailored_app, "tailored"),
    (schedule_app, "schedule"),
    (resume_app, "resume"),
    (profile_app, "profile"),
    (answers_app, "answers"),
    (user_app, "user"),
    (examples_app, "examples"),
    (programs_app, "programs"),
    (prompts_app, "prompts"),
    (config_app, "config"),
    (bench_app, "bench"),
):
    app.add_typer(sub, name=name)

console = Console()
_state: dict[str, Any] = {"user": DEFAULT_USER}


@app.callback()
def main(
    ctx: typer.Context,
    user: Annotated[
        str, typer.Option("--user", "-u", envvar="JOBAGENT_USER", help="User id to act as.")
    ] = DEFAULT_USER,
) -> None:
    from jobagent.llm.usage import set_default_tags

    set_default_tags(command=ctx.invoked_subcommand)  # tags every model call in llm_calls.jsonl
    try:
        _state["user"] = validate_user_id(user)
    except ConfigError as exc:
        raise typer.BadParameter(str(exc)) from exc


def _uid() -> str:
    return _state["user"]


def _fail(exc: Exception) -> None:
    console.print(f"[red]Error:[/red] {exc}")
    raise typer.Exit(1)


# ---------------------------------------------------------------------- init


@app.command()
def init() -> None:
    """Create the database, this user's folder and preferences file."""
    try:
        with open_services(_uid(), require_user=False) as s:
            created_user = UsersRepo(s.conn).ensure(_uid())
            files = create_user_files(s.ctx)
            console.print(f"User [bold]{_uid()}[/bold] {'created' if created_user else 'already exists'}.")
            console.print(f"Data folder: {s.ctx.paths.root}")
            for f in files:
                console.print(f"Created {f}")
            if s.ctx.llm.missing():
                console.print("Next: open the web app and choose your models and API key on Settings.")
    except ConfigError as exc:
        _fail(exc)


# -------------------------------------------------------------------- config


@config_app.command("check")
def config_check() -> None:
    """Show which model each role uses and whether its key is available (never prints keys)."""
    try:
        with open_services(_uid(), require_user=False) as s:
            t = Table("role", "model")
            for role in ("judge", "fast", "teacher"):
                t.add_row(role, "(not set)" if s.ctx.llm.missing() else s.ctx.llm.model_for(role))  # type: ignore[arg-type]
            console.print(t)
            console.print(f"Data dir: {s.ctx.data_dir}")
            problems = check_roles(s.ctx)
            for p in problems:
                console.print(f"[red]MISSING[/red] {p}")
            if problems:
                raise typer.Exit(1)
            console.print("[green]OK[/green]: every role has what it needs")
    except ConfigError as exc:
        _fail(exc)


# --------------------------------------------------------------------- users


@user_app.command("list")
def user_list() -> None:
    with open_services(DEFAULT_USER, require_user=False) as s:
        for uid in UsersRepo(s.conn).list():
            console.print(uid)


@user_app.command("export")
def user_export(dest: Annotated[Path, typer.Option(help="Folder to write the export into.")] = Path(".")) -> None:
    """Export all of this user's rows and files."""
    try:
        with open_services(_uid()) as s:
            out = UsersRepo(s.conn).export(s.ctx, dest.resolve())
            console.print(f"Exported to {out}")
    except ConfigError as exc:
        _fail(exc)


@user_app.command("delete")
def user_delete(yes: Annotated[bool, typer.Option("--yes", help="Confirm permanent deletion.")] = False) -> None:
    """Permanently delete this user's rows, files and workflow checkpoints."""
    if not yes:
        console.print(f"This permanently deletes user [bold]{_uid()}[/bold]. Re-run with --yes to confirm.")
        raise typer.Exit(1)
    try:
        with open_services(_uid()) as s:
            counts = UsersRepo(s.conn).delete(s.ctx)
            console.print(f"Deleted user {_uid()}: {counts}")
    except ConfigError as exc:
        _fail(exc)


# ------------------------------------------------------------------ examples


@examples_app.command("import")
def examples_import(module: str, file: Path) -> None:
    """Import JSONL lines: {"inputs": {...}, "gold": {...}, "source": "seed", "split": null}."""
    try:
        get_spec(module)
        with open_services(_uid()) as s:
            repo = ExamplesRepo(s.ctx, s.conn)
            n = 0
            for line in file.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    row = json.loads(line)
                    repo.add(module, row["inputs"], row["gold"], row.get("source", "seed"), row.get("split"))
                    n += 1
            console.print(f"Imported {n} examples for {module} (user {_uid()}); total {repo.count(module)}.")
    except (ConfigError, OSError, json.JSONDecodeError, KeyError) as exc:
        _fail(exc)


@examples_app.command("list")
def examples_list(module: str) -> None:
    try:
        with open_services(_uid()) as s:
            for r in ExamplesRepo(s.ctx, s.conn).list(module):
                console.print(f"{r.id[:8]}  {r.source:<15} {r.split or 'auto':<5} {r.inputs} -> {r.gold}")
    except ConfigError as exc:
        _fail(exc)


# ------------------------------------------------------------------ modules


@app.command("modules")
def modules() -> None:
    """List registered LLM modules."""
    for name, spec in sorted(REGISTRY.items()):
        console.print(f"{name}  (role: {spec.role})  {spec.description}")


@app.command("run")
def run(module: str, inp: Annotated[list[str], typer.Option("--input", "-i", help="key=value")]) -> None:
    """Run one module once with the role's model from .env and print the validated result."""
    try:
        inputs = dict(kv.split("=", 1) for kv in inp)
        with open_services(_uid()) as s:
            lm = build_lm(s.ctx, get_spec(module).role)
            result = run_module(s.ctx, s.conn, module, lm=lm, **inputs)
            console.print_json(result.value.model_dump_json())
            console.print(f"model={result.model} program=v{result.program_version or 0} usage={lm.usage.as_dict()}")
    except (ConfigError, ValueError) as exc:
        _fail(exc)


@app.command("report")
def report_cmd(
    day: Annotated[str | None, typer.Option("--date", help="YYYY-MM-DD (UTC). Default: today.")] = None,
) -> None:
    """Today's applications: submitted, held, failed, waiting for you. Also saved under reports/<date>.md."""
    from datetime import date

    from jobagent.apply import report
    from jobagent.apply.steps import day_summary
    from jobagent.llm.roles import call_log_path

    try:
        day = day or _local_today()
        date.fromisoformat(day)
        with open_services(_uid()) as s:
            text = report.render(
                day,
                report.attempts(s.conn, s.ctx.user_id, day),
                open_questions=report.open_questions(s.conn, s.ctx.user_id),
                cap=s.ctx.app.run.daily_application_cap,
                cost_usd=report.llm_cost(call_log_path(s.ctx), day),
                user_id=s.ctx.user_id,
                steps=day_summary(s.ctx, s.conn, day),
            )
            out = s.ctx.paths.root / "reports" / f"{day}.md"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text, encoding="utf-8")
    except (ConfigError, ValueError) as exc:
        _fail(exc)
    console.print(text, markup=False, highlight=False)
    console.print(f"Saved: {out}")


@app.command("usage")
def usage_cmd(
    by: Annotated[
        str, typer.Option(help="Group by: command, run_id, run_kind, module, phase, model, role, day, attempt.")
    ] = "module",
    since: Annotated[str | None, typer.Option(help="today, 7d, 12h or a date (default: everything).")] = None,
    run: Annotated[str | None, typer.Option(help="Only this run id.")] = None,
    module: Annotated[str | None, typer.Option(help="Only this module.")] = None,
    top: Annotated[int, typer.Option(help="Also list this many most expensive calls.")] = 5,
    runs: Annotated[
        bool, typer.Option("--runs", help="Also list recorded runs and their cost (older history).")
    ] = False,
) -> None:
    """Where your model spend went: every call is logged with tokens and cost (no prompt text)."""
    from jobagent.llm import report
    from jobagent.llm.roles import call_log_path
    from jobagent.llm.usage import read_calls

    try:
        with open_services(_uid()) as s:
            path = call_log_path(s.ctx)
            calls = report.select(read_calls(path), since=report.parse_since(since), run_id=run, module=module)
            if runs:
                _print_runs(s)
    except ValueError as exc:
        _fail(exc)
    if not calls:
        console.print(f"No model calls logged yet{' for this filter' if since or run or module else ''} ({path}).")
        return
    t = report.total(calls)
    tbl = Table(
        by, "calls", "cache hits", "input tok", "cached", "output tok", "reasoning", "cost $", "share", "$/call"
    )
    for g in [*report.group(calls, by), t]:
        tbl.add_row(
            g.key,
            str(g.calls),
            str(g.cache_hits),
            f"{g.input_tokens:,}",
            f"{100 * g.cached_tokens / g.input_tokens:.0f}%" if g.input_tokens else "-",
            f"{g.output_tokens:,}",
            f"{g.reasoning_tokens:,}",
            f"{g.cost_usd:.3f}",
            f"{100 * g.cost_usd / t.cost_usd:.0f}%" if t.cost_usd else "-",
            f"{g.per_call:.4f}",
            style="bold" if g is t else None,
        )
    console.print(tbl)
    if top:
        priciest = sorted((c for c in calls if not c.get("cache_hit")), key=lambda c: -(c.get("cost_usd") or 0))[:top]
        tt = Table("time", "command", "module", "phase", "model", "input", "output", "reasoning", "cost $", "secs")
        for c in priciest:
            tt.add_row(
                c["ts"][5:19].replace("T", " "),
                str(c.get("command") or ""),
                str(c.get("module") or ""),
                str(c.get("phase") or ""),
                str(c.get("model") or ""),
                f"{c.get('input_tokens') or 0:,}",
                f"{c.get('output_tokens') or 0:,}",
                f"{c.get('reasoning_tokens') or 0:,}",
                f"{c.get('cost_usd') or 0:.4f}",
                f"{(c.get('duration_ms') or 0) / 1000:.1f}",
            )
        console.print(tt)
    for line in report.findings(calls):
        console.print(f"- {line}", markup=False, highlight=False)


def _print_runs(s) -> None:
    rows = s.conn.execute(
        "SELECT id, kind, status, started_at, cost_usd FROM runs WHERE user_id = ? ORDER BY started_at",
        (s.ctx.user_id,),
    ).fetchall()
    t = Table("run", "kind", "status", "started (UTC)", "cost $")
    for r in rows:
        t.add_row(r[0], r[1], r[2] or "", (r[3] or "")[:16], f"{r[4] or 0:.3f}")
    t.add_row("", "", "", "total", f"{sum(r[4] or 0 for r in rows):.3f}", style="bold")
    console.print(t)


@app.command("learn")
def learn_cmd(
    force: Annotated[bool, typer.Option("--force", help="Learn now, however few labels are new.")] = False,
) -> None:
    """Re-learn the Matcher from your decisions (Apply/Skip, approve/decline). It takes over only if it agrees
    with your held-out decisions better than the current one."""
    from jobagent.matching.learn import maybe_learn

    try:
        with open_services(_uid()) as s:
            out = maybe_learn(s.ctx, s.conn, after=s.ctx.app.daily.learn_after_labels, force=force)
    except ConfigError as exc:
        _fail(exc)
    if "skipped" in out:
        console.print(f"Not now: {out['skipped']}.")
        return
    verdict = "ACTIVATED: new jobs are matched with it" if out["activated"] else "kept the current Matcher"
    new = "n/a" if out["candidate"] is None else f"{out['candidate']:.0%}"
    console.print(
        f"Learned from {out['labels_at']} labels: agreement with your held-out decisions "
        f"{out['baseline']:.0%} -> {new}; {verdict}. ({out['reason']}) cost ${out['cost_usd']:.4f}"
    )


@app.command("optimize")
def optimize_cmd(
    module: str,
    optimizer: Annotated[str | None, typer.Option(help="labeled_fewshot | bootstrap_fewshot | miprov2 | gepa")] = None,
) -> None:
    """Optimize a module on this user's examples; activates only if it beats the current program on dev."""
    try:
        with open_services(_uid()) as s:
            r = optimize(s.ctx, s.conn, module, optimizer=optimizer)  # type: ignore[arg-type]
            console.print(f"module={r.module} model={r.model} optimizer={r.optimizer} train={r.n_train} dev={r.n_dev}")
            console.print(f"baseline dev score={r.baseline.score:.3f}")
            if r.candidate:
                console.print(
                    f"candidate dev score={r.candidate.score:.3f} (schema-valid {r.candidate.schema_valid_rate:.0%}, "
                    f"hard failures {r.candidate.hard_failures})"
                )
            colour = "green" if r.activated else "yellow"
            console.print(f"[{colour}]{'ACTIVATED' if r.activated else 'NOT ACTIVATED'}[/{colour}]: {r.reason}")
            if r.path:
                console.print(f"saved {r.path}")
            console.print(f"cost ${r.cost_usd:.4f}")
    except ConfigError as exc:
        _fail(exc)


@app.command("eval")
def eval_cmd(
    module: str,
    model: Annotated[str | None, typer.Option(help="provider/model to evaluate instead of the role's model")] = None,
    reasoning_effort: Annotated[
        str | None, typer.Option(help="none | minimal | low | medium | high (reasoning models only)")
    ] = None,
    all_examples: Annotated[
        bool, typer.Option("--all", help="Score every example, not only the dev split (to compare models).")
    ] = False,
    max_cost: Annotated[float, typer.Option(help="Stop at this many USD.")] = 2.0,
) -> None:
    """Score the program in use on this user's dev examples."""
    try:
        with open_services(_uid()) as s:
            spec = get_spec(module)
            kw = {"reasoning_effort": reasoning_effort} if reasoning_effort else {}
            lm = build_lm(s.ctx, spec.role, model=model, budget_usd=max_cost, **kw)  # key looked up for this model
            res, label = eval_active(s.ctx, s.conn, module, lm, all_examples=all_examples)
            if reasoning_effort:
                label += f", reasoning {reasoning_effort}"
            u = lm.usage
            console.print(
                f"{module} on {lm.model} [{label}]: score={res.score:.3f} "
                f"schema-valid={res.schema_valid_rate:.0%} n={res.n} hard-failures={res.hard_failures} "
                f"cost=${u.cost_usd:.4f} (${u.cost_usd / max(u.calls, 1):.5f}/call, "
                f"{u.input_tokens // max(u.calls, 1)} in / {u.output_tokens // max(u.calls, 1)} out / "
                f"{u.reasoning_tokens // max(u.calls, 1)} reasoning tokens per call)"
            )
            for err in res.errors[:3]:
                console.print(f"  error: {err}", markup=False)
    except ConfigError as exc:
        _fail(exc)


# ------------------------------------------------------------------ programs


@bench_app.command("export")
def bench_export() -> None:
    """Freeze today's test sets (one file per module in data/users/<id>/evals/); unchanged sets keep their id."""
    from jobagent.app import build_qa
    from jobagent.bench.sets import export_sets
    from jobagent.core.clock import local_today

    try:
        with open_services(_uid()) as s:
            for ts, path in export_sets(s.ctx, s.conn, build_qa(s), local_today()):
                console.print(f"{ts.id}: {len(ts.cases)} cases -> {path}")
                for note in ts.notes:
                    console.print(f"  {note}", markup=False)
    except ConfigError as exc:
        _fail(exc)


def _safety_gate(s, *, force: bool = False):
    """Run the safety suite if the code, settings, models or active programs changed since the last check
    (bench.gate). Returns the gate state."""
    from jobagent.app import build_qa
    from jobagent.bench.gate import GATE_MAX_COST_USD, ensure_checked
    from jobagent.bench.report import run_bench, write_report
    from jobagent.profile.store import load_profile

    def run():
        r = run_bench(
            s.ctx,
            s.conn,
            qa=build_qa(s),
            profile=load_profile(s.ctx),
            build_lm=lambda role, **kw: build_lm(s.ctx, role, **kw),
            suites=["safety"],
            max_cost=GATE_MAX_COST_USD,
            log=lambda m: console.print(f"  {m}", markup=False),
        )
        r.report = write_report(s.ctx, r).name
        return r

    st, _ = ensure_checked(s.ctx, s.conn, run, force=force, log=lambda m: console.print(m, markup=False))
    return st


@bench_app.command("gate")
def bench_gate(
    force: Annotated[bool, typer.Option("--force", help="Run the safety suite even if nothing changed.")] = False,
) -> None:
    """Run the safety suite if anything the agent runs on changed since the last check. While it fails, nothing is
    submitted (apply runs check this themselves)."""
    from jobagent.bench.gate import describe

    try:
        with open_services(_uid()) as s:
            st = _safety_gate(s, force=force)
            colour = {"PASS": "green", "WARN": "yellow"}.get(st.verdict, "red")
            console.print(f"[{colour}]{describe(st)}[/{colour}]")
            if st.report:
                console.print(f"report: {st.report}")
            if st.blocks_submits:
                raise typer.Exit(1)
    except ConfigError as exc:
        _fail(exc)


@bench_app.command("run")
def bench_run(
    suite: Annotated[str, typer.Option(help="all, or modules,safety,retrieval,trajectory")] = "all",
    model: Annotated[str | None, typer.Option(help="provider/model to run instead of each role's model")] = None,
    max_cost: Annotated[float, typer.Option(help="Stop model calls at this many USD.")] = 1.0,
    fresh: Annotated[bool, typer.Option("--fresh", help="Freeze new test sets first.")] = False,
    set_id: Annotated[
        list[str] | None, typer.Option("--set", help="Use this frozen set id instead of the newest (repeatable).")
    ] = None,
) -> None:
    """Run the eval bench and write reports/bench-<date>.md (+ .json): PASS, WARN or FAIL."""
    from jobagent.app import build_qa
    from jobagent.bench.report import SUITES, run_bench, summary_line, write_report
    from jobagent.profile.store import load_profile

    suites = list(SUITES) if suite == "all" else [x.strip() for x in suite.split(",") if x.strip()]
    if bad := [x for x in suites if x not in SUITES]:
        _fail(ConfigError(f"unknown suite(s): {', '.join(bad)}; choose from {', '.join(SUITES)}"))
    try:
        with open_services(_uid()) as s:
            ids = {sid.rsplit("-", 2)[0]: sid for sid in set_id or []}
            r = run_bench(
                s.ctx,
                s.conn,
                qa=build_qa(s),
                profile=load_profile(s.ctx),
                build_lm=lambda role, **kw: build_lm(s.ctx, role, **kw),
                suites=suites,
                model=model,
                max_cost=max_cost,
                fresh=fresh,
                set_ids=ids,
                log=lambda m: console.print(m, markup=False),
            )
            path = write_report(s.ctx, r)
            colour = {"PASS": "green", "WARN": "yellow"}.get(r.verdict, "red")
            console.print(f"[{colour}]{summary_line(r)}[/{colour}]")
            for reason in r.reasons:
                console.print(f"  {reason}", markup=False)
            console.print(f"report: {path}")
            if r.verdict == "FAIL":
                raise typer.Exit(1)
    except ConfigError as exc:
        _fail(exc)


@programs_app.command("list")
def programs_list(module: Annotated[str | None, typer.Argument()] = None) -> None:
    try:
        with open_services(_uid()) as s:
            t = Table("id", "module", "model", "ver", "optimizer", "dev", "baseline", "cost", "active")
            for p in ProgramsRepo(s.ctx, s.conn).list(module):
                t.add_row(
                    p.id[:8],
                    p.module,
                    p.model,
                    str(p.version),
                    p.optimizer,
                    f"{p.dev_score:.3f}",
                    f"{p.baseline_dev_score:.3f}",
                    f"${p.cost_usd:.4f}",
                    "yes" if p.active else "",
                )
            console.print(t)
    except ConfigError as exc:
        _fail(exc)


@programs_app.command("activate")
def programs_activate(program_id: str) -> None:
    """Manually activate (or roll back to) one of this user's programs by id or id prefix."""
    try:
        with open_services(_uid()) as s:
            repo = ProgramsRepo(s.ctx, s.conn)
            matches = [p for p in repo.list() if p.id.startswith(program_id)]
            if len(matches) != 1:
                raise ConfigError(f"{len(matches)} programs match {program_id!r}; give a longer id.")
            p = repo.activate(matches[0].id)
            console.print(f"Activated {p.module} v{p.version} for {p.model}")
    except ConfigError as exc:
        _fail(exc)


# ------------------------------------------------------------------- prompts


@prompts_app.command("show")
def prompts_show(module: str) -> None:
    """Print the instructions and demonstrations the module currently uses for the role's model."""
    try:
        with open_services(_uid()) as s:
            spec = get_spec(module)
            model = s.ctx.llm.model_for(spec.role)
            loaded = load_program(spec, ProgramsRepo(s.ctx, s.conn), model)
            console.print(
                f"[bold]{module}[/bold] on {model}: "
                f"{'v' + str(loaded.version) + ' (' + loaded.scope + ')' if loaded.version else 'zero-shot baseline'}"
            )
            for name, predictor in loaded.program.named_predictors():
                console.print(f"\n[bold]{name}[/bold] instructions:\n{predictor.signature.instructions}")
                console.print(f"demos: {len(predictor.demos)}")
                for d in predictor.demos:
                    console.print(f"  - {dict(d)}")
    except ConfigError as exc:
        _fail(exc)


# ------------------------------------------------------------------- browser


def _report_login(status) -> None:
    color = "green" if status.logged_in else "yellow"
    console.print(f"[{color}]{status.describe()}[/{color}]")
    for path in status.evidence:
        console.print(f"  evidence: {path}")


@browser_app.command("login")
def browser_login() -> None:
    """Open the browser so you can sign in to LinkedIn by hand (once). The agent never sees your password."""
    from jobagent.browser.guards import StopRequested
    from jobagent.browser.session import open_session

    try:
        with open_services(_uid()) as s, open_session(s.ctx, s.browser, label="login") as session:
            status = session.login_status()
            if status.logged_in:
                _report_login(status)
                return
            timeout = s.ctx.app.browser.login_timeout_s
            session.open_login_page()
            console.print(
                f"Sign in to LinkedIn in the browser window (including any 2-step check). "
                f"Waiting up to {timeout / 60:.0f} min; nothing is typed or clicked for you."
            )
            status = session.wait_for_login(timeout)
            _report_login(status)
            if not status.logged_in:
                raise typer.Exit(2)
    except (ConfigError, StopRequested) as exc:
        _fail(exc)


@browser_app.command("check")
def browser_check() -> None:
    """Open the LinkedIn feed once (read-only) and report: signed in, login wall, checkpoint or rate limit."""
    from jobagent.browser.guards import StopRequested
    from jobagent.browser.session import open_session

    try:
        with open_services(_uid()) as s, open_session(s.ctx, s.browser, label="check") as session:
            status = session.login_status()
    except (ConfigError, StopRequested) as exc:
        _fail(exc)
    _report_login(status)
    if not status.logged_in:
        console.print("Run `jobagent browser login` to sign in.")
        raise typer.Exit(2)


# ------------------------------------------------------------------- search / jobs


def _search_targets(prefs, only: str | None = None) -> list[tuple[str, object]]:
    """(name, criteria) for each enabled job target with titles and locations; `only` picks one by name."""
    targets = prefs.search_targets()
    if only:
        targets = [t for t in targets if t[0].lower() == only.lower()]
        if not targets:
            raise ValueError(f"No enabled job target named {only!r}.")
    ready = [(n, c) for n, c in targets if c.titles and c.locations]
    if not ready:
        raise ValueError("Set titles and locations for a job target (Profile tab, or preferences.yaml).")
    return ready


def _search_all(session, repo, targets, *, limit: int, max_pages: int, on_event):
    """Search every target, sharing `limit` between them (an even share each, what one leaves the next uses)."""
    from jobagent.search.run import SearchStats, run_search

    stats = SearchStats()
    for i, (name, criteria) in enumerate(targets):
        left = limit - stats.saved
        if left <= 0:
            break
        share = -(-left // (len(targets) - i))
        if len(targets) > 1:
            on_event(f"target: {name}")
        run_search(
            session,
            repo,
            criteria,
            limit=share,
            max_pages=max_pages,
            on_event=on_event,
            target=name,
            stats=stats,
        )
    return stats


@app.command("search")
def search_cmd(
    limit: Annotated[int, typer.Option(help="Stop after saving this many new jobs.")] = 50,
    max_pages: Annotated[int, typer.Option(help="Result pages (25 jobs each) per title x location.")] = 4,
    title: Annotated[list[str] | None, typer.Option(help="Override preferences: job title (repeatable).")] = None,
    location: Annotated[list[str] | None, typer.Option(help="Override preferences: location name.")] = None,
    target: Annotated[str | None, typer.Option(help="Only this job target (by name).")] = None,
    posted_within: Annotated[
        int | None, typer.Option(help="Override: only jobs posted within this many days (1 = past 24 hours).")
    ] = None,
) -> None:
    """Search LinkedIn (read-only) for each of your job targets and save new jobs with their descriptions."""
    from jobagent.browser.guards import StopRequested
    from jobagent.browser.session import open_session
    from jobagent.config import SearchCriteria, load_preferences
    from jobagent.memory.repos import RunsRepo
    from jobagent.search.repo import JobsRepo

    try:
        with open_services(_uid()) as s:
            targets = _search_targets(load_preferences(s.ctx.paths.preferences), target)
            if title or location:
                name, criteria = targets[0]
                data = criteria.model_dump()
                data["titles"] = title or data["titles"]
                data["locations"] = location or data["locations"]
                targets = [(name, SearchCriteria.model_validate(data))]
            if posted_within:
                targets = [(n, c.model_copy(update={"posted_within_days": posted_within})) for n, c in targets]
            for name, criteria in targets:
                console.print(
                    f"[{name}] titles: {', '.join(criteria.titles)} | locations: "
                    f"{'; '.join(x.label() for x in criteria.locations)} | workplace: "
                    f"{', '.join(criteria.workplace_types) or 'any'} | posted within "
                    f"{criteria.posted_within_days or 'any'} days | Easy Apply only: {criteria.easy_apply_only}",
                    markup=False,
                )
            runs = RunsRepo(s.ctx, s.conn)
            run_id = runs.start("search")
            status = "failed"
            stats = None
            try:
                with open_session(s.ctx, s.browser, label="search") as session:
                    stats = _search_all(
                        session,
                        JobsRepo(s.ctx, s.conn),
                        targets,
                        limit=limit,
                        max_pages=max_pages,
                        on_event=lambda m: console.print(m, markup=False, highlight=False),
                    )
                status = "done"
            finally:
                runs.finish(run_id, status, 0.0, stats.as_dict() if stats else {})
    except BrowserBlockedError as exc:
        if note := _rate_limit_note(exc):
            console.print(note, markup=False)
            raise typer.Exit(EXIT_COOLING) from None
        console.print(f"[red]Stopped:[/red] {exc}")
        for path in exc.evidence:
            console.print(f"  evidence: {path}")
        raise typer.Exit(2) from None
    except (ConfigError, ValueError, StopRequested) as exc:
        _fail(exc)
    console.print(
        f"\nSaved {stats.saved} new jobs ({stats.no_description} without a description) from {stats.cards} cards on "
        f"{stats.pages} pages; already known {stats.known}; filtered {sum(stats.filtered.values())} "
        f"{dict(stats.filtered) or ''}"
    )


@jobs_app.command("list")
def jobs_list(
    status: Annotated[str | None, typer.Option(help="Only this status, e.g. DISCOVERED.")] = None,
    limit: Annotated[int, typer.Option(help="Rows to show.")] = 50,
) -> None:
    """Jobs saved by search, newest first."""
    from jobagent.search.repo import JobsRepo

    with open_services(_uid()) as s:
        repo = JobsRepo(s.ctx, s.conn)
        rows = repo.list(status, limit)
        counts = repo.counts()
    t = Table("job id", "title", "company", "location", "where", "salary", "score", "status")
    for r in rows:
        match = json.loads(r["match_json"]) if r["match_json"] else {}
        reason = match.get("filtered_reason")
        if match.get("user_label"):
            reason = f"your label: {match['user_label']['decision']}"
        t.add_row(
            r["job_id"],
            r["title"],
            r["company"],
            r["location"] or "",
            r["workplace_type"] or "",
            r["salary_text"] or "",
            "" if r["match_score"] is None else f"{r['match_score']:.0f}",
            r["status"] + (f" ({reason})" if reason else ""),
        )
    console.print(t)
    console.print(" | ".join(f"{k}: {v}" for k, v in sorted(counts.items())) or "No jobs yet. Run `jobagent search`.")


@jobs_app.command("show")
def jobs_show(job_id: str) -> None:
    """One saved job with its description."""
    from jobagent.search.repo import JobsRepo

    with open_services(_uid()) as s:
        r = JobsRepo(s.ctx, s.conn).get(job_id)
    if r is None:
        _fail(ValueError(f"No saved job {job_id}."))
    console.print(f"[bold]{r['title']}[/bold] - {r['company']}")
    console.print(
        " | ".join(
            x
            for x in (
                r["location"],
                r["workplace_type"],
                r["employment_type"],
                r["salary_text"],
                r["applicants"],
                r["posted_at"],
                r["url"],
            )
            if x
        )
    )
    console.print(f"Status: {r['status']}")
    match = json.loads(r["match_json"]) if r["match_json"] else {}
    if match.get("filtered_reason"):
        console.print(f"Filtered out: {match['filtered_reason']}", markup=False)
    if res := match.get("result"):
        console.print(f"Matcher: {res['decision']} ({res['score']}) - {res.get('summary', '')}", markup=False)
        for st in res.get("strengths", []):
            console.print(f"  + {st['point']}  {', '.join(st.get('evidence', []))}", markup=False)
        for g in res.get("gaps", []):
            console.print(f"  - {g['requirement']}{' (must-have)' if g.get('must_have') else ''}", markup=False)
        for a in match.get("adjustments", []):
            console.print(f"  code check: {a}", markup=False)
    if lab := match.get("user_label"):
        console.print(f"Your label: {lab['decision']}" + (f" - {lab['note']}" if lab.get("note") else ""), markup=False)
    console.print()
    console.print(r["description"] or "(no description saved)", markup=False, highlight=False)


# ------------------------------------------------------------------- matching


def _matching_inputs(s):
    from jobagent.config import load_preferences
    from jobagent.profile.store import load_profile

    profile = load_profile(s.ctx)
    if profile is None:
        _fail(ValueError("No profile yet: run `jobagent profile import-resume` first."))
    return profile, load_preferences(s.ctx.paths.preferences)


@app.command("match")
def match_cmd(
    limit: Annotated[int | None, typer.Option(help="Match at most this many jobs.")] = None,
    job: Annotated[list[str] | None, typer.Option(help="Only this job id (repeatable).")] = None,
    rematch: Annotated[
        bool, typer.Option(help="Also re-match jobs already matched or filtered (not labelled).")
    ] = False,
    max_cost: Annotated[float, typer.Option(help="Stop when this run's model cost reaches this many USD.")] = 3.0,
) -> None:
    """Pre-filter saved jobs by your rules, then ask the Matcher: apply, review or skip."""
    from jobagent.llm.usage import BudgetExceededError
    from jobagent.matching.label import user_label
    from jobagent.matching.match import REMATCHABLE, match_jobs
    from jobagent.memory.repos import RunsRepo
    from jobagent.search.repo import DISCOVERED, JobsRepo

    try:
        with open_services(_uid()) as s:
            profile, prefs = _matching_inputs(s)
            repo = JobsRepo(s.ctx, s.conn)
            wanted = REMATCHABLE if rematch else (DISCOVERED,)
            rows = [r for r in reversed(repo.list()) if r["status"] in wanted and not user_label(r)]
            if job:
                rows = [r for r in rows if r["job_id"] in set(job)]
            rows = rows[:limit] if limit else rows
            if not rows:
                console.print("Nothing to match." + ("" if rematch else " (Use --rematch to redo matched jobs.)"))
                return
            lm = build_lm(s.ctx, "judge", budget_usd=max_cost)
            console.print(f"Matching {len(rows)} jobs with {lm.model} (cost cap ${max_cost:.2f})")
            runs = RunsRepo(s.ctx, s.conn)
            run_id = runs.start("match")
            status, stats = "failed", None
            try:
                stats = match_jobs(
                    s.ctx,
                    s.conn,
                    lm=lm,
                    profile=profile,
                    prefs=prefs,
                    settings=s.ctx.app.matching,
                    jobs=rows,
                    on_event=lambda m: console.print(m, markup=False, highlight=False),
                )
                status = "stopped" if stats.stopped else "done"
            except BudgetExceededError as exc:
                status = "budget_exceeded"
                console.print(f"[yellow]Stopped:[/yellow] {exc} Jobs not reached stay DISCOVERED.")
            finally:
                runs.finish(run_id, status, lm.usage.cost_usd, stats.as_dict() if stats else {})
            if stats:
                console.print(
                    f"\n{stats.jobs} jobs: {stats.decisions} | filtered {stats.filtered or 0} | "
                    f"adjusted by code checks {stats.adjusted} | no valid answer {stats.invalid} | "
                    f"cost ${lm.usage.cost_usd:.3f}"
                )
    except (ConfigError, ValueError) as exc:
        _fail(exc)


def _show_job_for_label(job: dict, n: int, total: int, full: bool = False) -> None:
    from jobagent.matching.label import matcher_guess, user_label

    console.rule(f"{n}/{total}  {job['job_id']}")
    console.print(f"[bold]{job['title']}[/bold] - {job['company']}")
    console.print(
        " | ".join(
            x
            for x in (
                job["location"],
                job["workplace_type"],
                job["employment_type"],
                job["salary_text"],
                job["applicants"],
            )
            if x
        ),
        markup=False,
    )
    desc = job["description"] or ""
    console.print(
        desc if full or len(desc) <= 1500 else desc[:1500] + " ...[d = full description]", markup=False, highlight=False
    )
    guess = matcher_guess(job)
    if guess:
        console.print(
            f"\n[cyan]Matcher:[/cyan] {guess['decision']} ({guess.get('score')}) - {guess.get('summary', '')}"
        )
        for g in guess.get("gaps", [])[:5]:
            console.print(f"  gap{' (must)' if g.get('must_have') else ''}: {g['requirement']}", markup=False)
    label = user_label(job)
    if label:
        console.print(f"[magenta]Your label:[/magenta] {label['decision']}")


def _label_loop(jobs: list[dict]) -> None:
    from jobagent.matching.label import record_label

    keys = {"a": "apply", "r": "review", "s": "skip"}
    with open_services(_uid()) as s:
        profile, prefs = _matching_inputs(s)
        done = 0
        for i, job in enumerate(jobs, 1):
            full = False
            while True:
                _show_job_for_label(job, i, len(jobs), full)
                choice = typer.prompt("[a]pply / [r]eview / [s]kip / [n]ext / [d]escription / [q]uit", default="n")
                choice = choice.strip().lower()[:1]
                if choice == "d":
                    full = True
                    continue
                break
            if choice == "q":
                break
            if choice not in keys:
                continue
            note = typer.prompt("Why (optional, Enter to skip)", default="", show_default=False)
            record_label(s.ctx, s.conn, job, keys[choice], profile=profile, prefs=prefs, note=note.strip())
            done += 1
        n = ExamplesRepo(s.ctx, s.conn).count("matcher")
    console.print(f"\nSaved {done} labels. Matcher examples: {n}. With 20+, run `jobagent optimize matcher`.")


@label_app.command("jobs")
def label_jobs(
    limit: Annotated[int, typer.Option(help="Jobs to show.")] = 50,
    status: Annotated[str | None, typer.Option(help="Only jobs with this status.")] = None,
    again: Annotated[bool, typer.Option(help="Include jobs you already labelled.")] = False,
) -> None:
    """Mark saved jobs apply / review / skip, one at a time (30-50 take about 15 minutes)."""
    from jobagent.matching.label import jobs_to_label
    from jobagent.search.repo import JobsRepo

    with open_services(_uid()) as s:
        jobs = jobs_to_label(JobsRepo(s.ctx, s.conn), status=status, include_labelled=again)[:limit]
    if not jobs:
        console.print("No jobs to label. Run `jobagent search` (and `jobagent match` to see the Matcher's guess).")
        return
    _label_loop(jobs)


@review_app.command("applications")
def review_applications(
    status: Annotated[str, typer.Option(help="pending, approved, declined, expired, used, superseded or all.")] = (
        "pending"
    ),
) -> None:
    """Applications prepared for you to check (`apply --mode prepare`): approve or decline each."""
    from jobagent.apply.review import ReviewsRepo

    with open_services(_uid()) as s:
        repo = ReviewsRepo(s.ctx, s.conn)
        repo.expire_old()
        rows = repo.list(None if status == "all" else status)
    if not rows:
        hint = " Run `jobagent apply --mode prepare`." if status == "pending" else ""
        console.print(f"No {status} reviews.{hint}")
        return
    t = Table("review", "job", "title", "company", "answers", "check", "status", "created", "expires")
    for r in rows:
        p = r["packet"]
        t.add_row(
            r["id"][:8],
            r["job_id"],
            str(p["job"].get("title")),
            str(p["job"].get("company")),
            str(len(p.get("answers", []))),
            str(len(p.get("needs_review", [])) + len(p.get("changes", []))),
            r["status"],
            r["created_at"],
            r["expires_at"] or "",
        )
    console.print(t)
    console.print("Read one: `jobagent review show ID` · then `review approve ID` or `review decline ID`.")


@review_app.command("show")
def review_show(review_id: str) -> None:
    """Everything that would be sent for one prepared application."""
    from jobagent.apply.review import ReviewsRepo, format_packet

    with open_services(_uid()) as s:
        r = ReviewsRepo(s.ctx, s.conn).get(review_id)
    if r is None:
        _fail(ValueError(f"No review {review_id}."))
    console.print(format_packet(r["packet"], review_id=r["id"][:8], status=r["status"]), markup=False, highlight=False)


@review_app.command("approve")
def review_approve(
    review_id: str,
    yes: Annotated[bool, typer.Option("--yes", help="Approve without showing it again (you already read it).")] = False,
) -> None:
    """Approve one prepared application: the next `submit-approved` sends it if the form is unchanged."""
    from jobagent.apply.review import ReviewsRepo, format_packet

    try:
        with open_services(_uid()) as s:
            repo = ReviewsRepo(s.ctx, s.conn)
            r = repo.get(review_id)
            if r is None:
                _fail(ValueError(f"No review {review_id}."))
            if not yes:
                console.print(format_packet(r["packet"], review_id=r["id"][:8], status=r["status"]), markup=False)
                if not typer.confirm("Approve sending exactly this?", default=False):
                    console.print("Not approved.")
                    return
            days = s.ctx.app.apply.approval_expiry_days
            repo.approve(r["id"], days)
    except (KeyError, ValueError) as exc:
        _fail(exc)
    console.print(f"Approved (valid {days:g} days). Send with `jobagent submit-approved`, or wait for the next run.")


@review_app.command("decline")
def review_decline(
    review_id: str, note: Annotated[str | None, typer.Option(help="Why (kept with the review).")] = None
) -> None:
    """Decline one prepared application: nothing is sent; the job is held."""
    from jobagent.apply.review import ReviewsRepo

    try:
        with open_services(_uid()) as s:
            ReviewsRepo(s.ctx, s.conn).decline(review_id, note)
    except (KeyError, ValueError) as exc:
        _fail(exc)
    console.print("Declined. Nothing was sent; the job is held.")


@review_app.command("matches")
def review_matches(
    status: Annotated[str, typer.Option(help="NEEDS_REVIEW, MATCHED or SKIPPED.")] = "NEEDS_REVIEW",
    limit: Annotated[int, typer.Option(help="Jobs to show.")] = 50,
) -> None:
    """Go through the Matcher's decisions; your overrides become training examples."""
    from jobagent.matching.label import jobs_to_label
    from jobagent.search.repo import JobsRepo

    with open_services(_uid()) as s:
        jobs = jobs_to_label(JobsRepo(s.ctx, s.conn), status=status)[:limit]
    if not jobs:
        console.print(f"No unlabelled {status} jobs.")
        return
    _label_loop(jobs)


# ------------------------------------------------------------------- apply


@app.command("apply")
def apply_cmd(
    job: Annotated[list[str] | None, typer.Option(help="This job id (repeatable). Default: best MATCHED jobs.")] = None,
    limit: Annotated[int, typer.Option(help="At most this many jobs.")] = 1,
    no_llm: Annotated[
        bool, typer.Option("--no-llm", help="No model calls: unknown questions go straight to you.")
    ] = False,
    no_tailor: Annotated[
        bool, typer.Option("--no-tailor", help="Upload your base resume even where a tailored one exists.")
    ] = False,
    mode: Annotated[
        str | None,
        typer.Option(
            help="dry_run (never submits), prepare (saves a review packet for `jobagent review`, never submits) "
            "or review (you confirm each submit). Default: run.mode. auto only when run.mode is auto in settings.toml."
        ),
    ] = None,
    unattended: Annotated[
        bool,
        typer.Option(
            "--unattended", help="Never prompt: questions are parked for the web UI (prepare / dry_run only)."
        ),
    ] = False,
) -> None:
    """Fill Easy Apply forms to the review page, asking you what only you know; submit only as the mode allows."""
    if mode == "approved":
        _fail(ValueError("Use `jobagent submit-approved` to send applications you approved."))
    if unattended and mode not in ("prepare", "dry_run"):
        _fail(ValueError("--unattended works with --mode prepare or dry_run (nothing is submitted)."))
    if not unattended:
        _apply_run(job=job, limit=limit, no_llm=no_llm, no_tailor=no_tailor, mode=mode)
        return
    from jobagent.workflow.daily import StepBlocked

    try:
        out = _apply_run(job=job, limit=limit, no_llm=no_llm, no_tailor=no_tailor, mode=mode, unattended=True)
    except StepBlocked as exc:
        if exc.rate_limited:
            console.print(str(exc), markup=False)
            raise typer.Exit(EXIT_COOLING) from exc
        console.print(f"[red]LinkedIn needs you:[/red] {exc}")
        raise typer.Exit(2) from exc
    console.print(f"Done: {len(out)} job(s). " + ", ".join(f"{k}: {v}" for k, v in out.items()))


@app.command("submit-approved")
def submit_approved_cmd(
    limit: Annotated[int, typer.Option(help="At most this many applications.")] = 5,
    no_llm: Annotated[bool, typer.Option("--no-llm", help="No model calls.")] = False,
    unattended: Annotated[
        bool, typer.Option("--unattended", help="Never prompt: new questions are parked (the web UI uses this).")
    ] = False,
) -> None:
    """Send the applications you approved (`jobagent review approve`): only if the form still matches exactly."""
    from jobagent.core.notify import Notification, notifier
    from jobagent.workflow.daily import StepBlocked, send_notification

    def notify(note: Notification) -> None:
        if unattended:  # started from the web UI: tell you when it's done
            with open_services(_uid()) as s:
                notifier(s.ctx.app.notify, s.ctx.secrets.get, lambda m: console.print(m, markup=False))(note)

    try:
        out = _apply_run(job=None, limit=limit, no_llm=no_llm, no_tailor=False, mode="approved", unattended=unattended)
    except StepBlocked as exc:
        if exc.rate_limited:  # not yours to fix: the agent sends them after the pause
            console.print(str(exc), markup=False)
            raise typer.Exit(EXIT_COOLING) from exc
        console.print(f"[red]LinkedIn needs you:[/red] {exc}")
        notify(Notification("Job Agent: LinkedIn needs you", str(exc), high=True, needs_you=True))
        raise typer.Exit(2) from exc
    if unattended:
        console.print(f"Done: {len(out)} job(s). " + ", ".join(f"{k}: {v}" for k, v in out.items()))
        if out:
            notify(send_notification(out))


def _apply_run(
    *, job: list[str] | None, limit: int, no_llm: bool, no_tailor: bool, mode: str | None, unattended: bool = False
) -> dict[str, str]:
    """Run the apply graph over jobs. Unattended (daily run): questions are parked, never prompted; a blocked page
    raises StepBlocked instead of exiting."""
    from jobagent.apply.repo import APPLYABLE, ApplyRepo
    from jobagent.apply.review import ReviewsRepo, pinned_values
    from jobagent.apply.steps import StepRecorder, StepsRepo
    from jobagent.browser.guards import DailyCap, StopRequested
    from jobagent.browser.pages.easy_apply import EasyApplyModal
    from jobagent.browser.session import open_session
    from jobagent.memory.repos import RunsRepo
    from jobagent.observability import telemetry
    from jobagent.search.repo import JobsRepo
    from jobagent.tailoring.build import load_change_log, tailored_cover_letter_for, tailored_resume_for
    from jobagent.workflow.apply_graph import Runtime, apply_one, build_graph, checkpointer_for

    try:
        with open_services(_uid()) as s:
            configured = s.ctx.app.run.mode
            mode = mode or configured
            if mode not in ("dry_run", "prepare", "review", "auto", "approved"):
                _fail(ValueError(f"--mode must be dry_run, prepare, review or auto, not {mode!r}."))
            if mode == "auto" and configured != "auto":
                _fail(ValueError('auto mode submits without asking: set run.mode = "auto" in settings.toml first.'))
            submits = mode in ("review", "auto", "approved")
            # Only runs that can submit need the safety check (prepare and dry runs never submit). The agent loop
            # runs it as its own step after a change, so this is normally already done and costs nothing here.
            gate = _safety_gate(s) if submits else None
            if gate is not None and gate.blocks_submits:
                from jobagent.bench.gate import describe

                msg = describe(gate) + "\nFix it, then `jobagent bench gate --force`."
                if unattended:
                    raise RuntimeError("not submitting: " + msg)
                _fail(RuntimeError("Not submitting: " + msg))
            cap = DailyCap(s.conn, s.ctx.user_id, s.ctx.app.run.daily_application_cap)
            reviews = ReviewsRepo(s.ctx, s.conn)
            for j in reviews.expire_old():
                console.print(f"Approval expired for job {j} (held; prepare it again for a fresh review).")
            if submits and cap.remaining() == 0:
                console.print(f"Daily application cap reached ({cap.cap} today). Nothing to do until tomorrow.")
                return {}
            jobs_repo, apply_repo = JobsRepo(s.ctx, s.conn), ApplyRepo(s.ctx, s.conn)
            if job:
                rows = [r for j in job if (r := jobs_repo.get(j))]
                missing = set(job) - {r["job_id"] for r in rows}
                if missing:
                    _fail(ValueError(f"No saved job {', '.join(sorted(missing))}."))
            elif mode == "approved":
                rows = [r for r in jobs_repo.list() if r["status"] == "APPROVED" and reviews.approved_for(r["job_id"])]
            else:
                from jobagent.apply.review_queue import review_floor

                floor = review_floor(s.ctx, s.conn).floor if mode == "prepare" else 0
                declined = reviews.declined_job_ids()  # you said no: never picked again by itself

                def pick(r) -> bool:
                    if not r["easy_apply"] or r["job_id"] in declined:
                        return False
                    if r["status"] == "NEEDS_REVIEW":  # prepared for Review, where you decide (nothing is sent)
                        return bool(floor) and (r["match_score"] or 0) >= floor
                    return r["status"] in APPLYABLE

                rows = [r for r in jobs_repo.list() if pick(r)]
                rows.sort(key=lambda r: (r["status"] != "MATCHED", -(r["match_score"] or 0)))
            if not rows:
                console.print(
                    "Nothing approved to send. See `jobagent review applications`."
                    if mode == "approved"
                    else "No jobs to apply to. Run `jobagent match`, or pass --job ID."
                )
                return {}
            qa = build_qa(s, embeddings=True) if not no_llm else _offline_qa(s)
            resume = _base_resume(s)
            prefs = _load_prefs_or_none(s)
            use_tailored = s.ctx.app.tailoring.enabled and not no_tailor
            mode_text = {
                "dry_run": "dry run (fills up to the review page, never submits)",
                "prepare": "prepare (fills to the review page, saves a review packet, never submits)",
                "approved": f"submit approved (only if unchanged; {cap.remaining()} of {cap.cap} left today)",
                "review": f"review (you confirm each submit; {cap.remaining()} of {cap.cap} left today)",
                "auto": f"AUTO (submits when every check passes, else asks you; {cap.remaining()} left today)",
            }[mode]
            console.print(
                f"Mode: {mode_text} | base resume: {resume or 'none'} | "
                f"tailored resumes: {'used when made' if use_tailored else 'off'} | "
                f"model calls: {'off' if no_llm else 'on'}"
            )
            ask = (lambda q: None) if unattended else s.channel.ask  # None = skipped: the question is parked
            runs = RunsRepo(s.ctx, s.conn)
            run_id = runs.start("apply")
            results: dict[str, str] = {}
            status = "failed"
            try:
                graph = build_graph(checkpointer_for(s.ctx.data_dir / "checkpoints.db"))
                with open_session(s.ctx, s.browser, label="apply") as session:
                    rt = Runtime(
                        EasyApplyModal(session),
                        qa,
                        apply_repo,
                        resume,
                        max_error_rounds=s.ctx.app.apply.max_error_rounds,
                        capture=session.capture,
                        cap=cap if submits else None,
                        auto_confidence=s.ctx.app.qa.auto_confidence,
                        allow_generated_text_auto=s.ctx.app.apply.allow_generated_text_auto,
                        confirmation_timeout_s=s.ctx.app.apply.confirmation_timeout_s,
                        reviews=reviews,
                        steps=StepRecorder(
                            StepsRepo(s.ctx, s.conn), run_id, lms=[qa.fast_lm, qa.judge_lm], pacer=session.pacer
                        ),
                    )
                    StepsRepo(s.ctx, s.conn).prune(s.ctx.app.apply.step_log_days)
                    rows = _skip_applied_by_you(session, apply_repo, rows)
                    counted = 0  # closed jobs don't count: the next one in line takes their place
                    for r in rows:
                        if counted >= limit:
                            break
                        if submits and cap.remaining() == 0:
                            console.print(f"Daily application cap reached ({cap.cap}): stopping.")
                            break
                        console.rule(f"{r['job_id']}  {r['title']} - {r['company']}")
                        tailored = tailored_resume_for(s.ctx, r["job_id"]) if use_tailored else None
                        rt.resume = tailored or _target_resume(s, prefs, r) or resume
                        rt.tailored = bool(tailored)
                        rating = ((load_change_log(s.ctx, r["job_id"]) or {}).get("rating") or {}) if tailored else {}
                        rt.tailoring_rating = rating.get("value")
                        rt.cover_letter = tailored_cover_letter_for(s.ctx, r["job_id"]) if use_tailored else None
                        if tailored:
                            console.print(f"Tailored resume: {tailored}")
                        rt.approved_review = reviews.approved_for(r["job_id"]) if mode == "approved" else None
                        rt.pinned = pinned_values(rt.approved_review["packet"]) if rt.approved_review else {}
                        with telemetry.span(
                            "job", job_id=r["job_id"], title=r["title"], company=r["company"], tailored=bool(tailored)
                        ):
                            try:
                                out = apply_one(
                                    graph, rt, user_id=s.ctx.user_id, run_id=run_id, job=r, mode=mode, ask=ask
                                )
                            except BaseException:
                                if apply_repo.status(r["job_id"]) == "APPLYING":
                                    apply_repo.set_status(r["job_id"], "FAILED")
                                raise
                            results[r["job_id"]] = out.get("result", "?")
                            _print_apply_result(out)
                            if out.get("result") == "AWAITING_APPROVAL" and r["job_id"] in reviews.auto_approve():
                                results[r["job_id"]] = "APPROVED"
                                console.print(
                                    f"Approved automatically: score above {s.ctx.app.apply.auto_approve_above} and "
                                    "nothing flagged to check. Waiting to send."
                                )
                            if _not_counted(out):
                                console.print("Not counted toward the limit: the next job in line takes its place.")
                                if rt.approved_review:  # a closed job's approval can't be used: close it
                                    reviews.close(rt.approved_review["id"], str(out.get("reason") or "")[:300])
                            else:
                                counted += 1
                            telemetry.set_attributes(result=out.get("result"))
                            telemetry.count("apply", result=out.get("result"))
                status = "done"
            finally:
                runs.finish(run_id, status, _qa_cost(qa), {"results": results})
            console.print("\n" + " | ".join(f"{k}: {v}" for k, v in results.items()))
            return results
    except BrowserBlockedError as exc:
        note = _rate_limit_note(exc)
        if unattended:
            from jobagent.workflow.daily import StepBlocked

            raise StepBlocked(note or str(exc), rate_limited=bool(note)) from exc
        if note:
            console.print(note, markup=False)
            raise typer.Exit(EXIT_COOLING) from None
        console.print(f"[red]Stopped:[/red] {exc}")
        for path in exc.evidence:
            console.print(f"  evidence: {path}")
        raise typer.Exit(2) from None
    except (ConfigError, ValueError, StopRequested) as exc:
        _fail(exc)


# ------------------------------------------------------------------- daily run


def _daily_steps(uid: str, log) -> dict:
    """The real steps of the daily run (each opens its own services and browser session)."""
    from jobagent.browser.session import open_session
    from jobagent.config import load_preferences
    from jobagent.llm.roles import call_log_path
    from jobagent.workflow.daily import StepBlocked

    def settings():
        with open_services(uid) as s:
            return s.ctx.app

    app_settings = settings()
    d = app_settings.daily

    def budget_left() -> float:
        from jobagent.apply import report

        with open_services(uid) as s:
            spent = report.llm_cost(call_log_path(s.ctx), _local_today())
        return max(0.0, d.max_cost_usd - spent)

    def discover() -> dict:
        from jobagent.memory.repos import RunsRepo
        from jobagent.search.repo import JobsRepo

        with open_services(uid) as s:
            targets = _search_targets(load_preferences(s.ctx.paths.preferences))
            runs = RunsRepo(s.ctx, s.conn)
            run_id, status, stats = runs.start("search"), "failed", None
            try:
                with open_session(s.ctx, s.browser, label="search") as session:
                    stats = _search_all(
                        session,
                        JobsRepo(s.ctx, s.conn),
                        targets,
                        limit=d.discover_limit,
                        max_pages=d.discover_max_pages,
                        on_event=log,
                    )
                status = "done"
            except BrowserBlockedError as exc:
                note = _rate_limit_note(exc)
                raise StepBlocked(note or str(exc), rate_limited=bool(note)) from exc
            finally:
                runs.finish(run_id, status, 0.0, stats.as_dict() if stats else {})
            return stats.as_dict()

    def match() -> dict:
        from jobagent.llm.usage import BudgetExceededError
        from jobagent.matching.label import user_label
        from jobagent.matching.match import match_jobs
        from jobagent.memory.repos import RunsRepo
        from jobagent.search.repo import DISCOVERED, JobsRepo

        with open_services(uid) as s:
            profile, prefs = _matching_inputs(s)
            rows = [
                r for r in reversed(JobsRepo(s.ctx, s.conn).list()) if r["status"] == DISCOVERED and not user_label(r)
            ]
            if not rows:
                return {"jobs": 0}
            lm = build_lm(s.ctx, "judge", budget_usd=budget_left())
            runs = RunsRepo(s.ctx, s.conn)
            run_id, status, stats = runs.start("match"), "failed", None
            try:
                stats = match_jobs(
                    s.ctx,
                    s.conn,
                    lm=lm,
                    profile=profile,
                    prefs=prefs,
                    settings=s.ctx.app.matching,
                    jobs=rows,
                    on_event=log,
                )
                status = "done"
            except BudgetExceededError as exc:
                status = "budget_exceeded"
                log(f"match stopped: {exc}")
            finally:
                runs.finish(run_id, status, lm.usage.cost_usd, stats.as_dict() if stats else {})
            return stats.as_dict() if stats else {"status": status}

    def tailor() -> dict:
        from jobagent.llm.usage import BudgetExceededError
        from jobagent.profile.store import load_profile
        from jobagent.search.repo import JobsRepo
        from jobagent.tailoring.build import TailorError, load_change_log, tailor_resume

        done: dict[str, str] = {}
        with open_services(uid) as s:
            profile = load_profile(s.ctx)
            rows = [r for r in JobsRepo(s.ctx, s.conn).list() if r["status"] == "MATCHED" and r["easy_apply"]]
            rows = [r for r in rows if not load_change_log(s.ctx, r["job_id"])]
            rows.sort(key=lambda r: -(r["match_score"] or 0))
            for r in rows[: d.tailor_limit]:
                lm = build_lm(s.ctx, "judge", budget_usd=budget_left())
                try:
                    tailor_resume(
                        s.ctx,
                        s.conn,
                        lm=lm,
                        profile=profile,
                        job=r,
                        settings=s.ctx.app.tailoring,
                        resume_settings=s.ctx.app.resume,
                    )
                    done[r["job_id"]] = "tailored"
                except (TailorError, BudgetExceededError) as exc:
                    done[r["job_id"]] = f"base resume ({exc})"
        return done

    def submit_approved() -> dict:
        with open_services(uid) as s:
            limit = s.ctx.app.run.daily_application_cap
        return _apply_run(job=None, limit=limit, no_llm=False, no_tailor=False, mode="approved", unattended=True)

    def prepare() -> dict:
        from jobagent.apply.review_queue import review_floor, review_target, slots, waiting_in_review

        # fill Review up to its target, best jobs first (docs/workflow/12-review-queue.md)
        with open_services(uid) as s:
            n, waiting = slots(s.ctx, s.conn), waiting_in_review(s.ctx, s.conn)
            target, floor = review_target(s.ctx, s.conn), review_floor(s.ctx, s.conn)
        log(f"Review: {waiting} waiting, {target} more can be sent today; preparing up to {n}; floor {floor.why}")
        if not n:
            return {"skipped": f"Review has {waiting} job(s) waiting; {target} more can be sent today"}
        return _apply_run(job=None, limit=n, no_llm=False, no_tailor=False, mode="prepare", unattended=True)

    def learn() -> dict:
        from jobagent.matching.learn import maybe_learn

        with open_services(uid) as s:
            return maybe_learn(s.ctx, s.conn, after=d.learn_after_labels)

    def bench() -> dict:
        from jobagent.app import build_qa
        from jobagent.bench.report import SUITES, run_bench, summary_line, write_report
        from jobagent.profile.store import load_profile

        with open_services(uid) as s:
            r = run_bench(
                s.ctx,
                s.conn,
                qa=build_qa(s),
                profile=load_profile(s.ctx),
                build_lm=lambda role, **kw: build_lm(s.ctx, role, **kw),
                suites=list(SUITES),
                max_cost=min(d.bench_max_cost_usd, budget_left()),  # same frozen sets each week: comparable
                log=log,
            )
            path = write_report(s.ctx, r)
        return {"verdict": r.verdict, "summary": summary_line(r), "report": path.name, "reasons": r.reasons[:5]}

    steps = {"match": match, "submit_approved": submit_approved}
    if d.bench_weekday and _local_today().strftime("%a").lower()[:3] == d.bench_weekday:
        steps["bench"] = bench
    if d.learn_after_labels:
        steps["learn"] = learn
    if d.discover_limit:
        steps["discover"] = discover
    if d.tailor_limit and app_settings.tailoring.enabled:
        steps["tailor"] = tailor
    if d.prepare_limit:
        steps["prepare"] = prepare
    return steps


def _not_counted(out: dict) -> bool:
    """A job the agent couldn't even start (closed, no Easy Apply any more, or applied by you): it doesn't use up one
    of the run's --limit places, so a closed job never costs Review a slot."""
    from jobagent.browser.pages.easy_apply import NO_EASY_APPLY

    result, reason = out.get("result"), str(out.get("reason") or "")
    return result == "APPLIED_ELSEWHERE" or (result == "SKIPPED" and reason.startswith(NO_EASY_APPLY))


def _skip_applied_by_you(session, apply_repo, rows: list[dict]) -> list[dict]:
    """Read LinkedIn's Applied list first: jobs you applied to yourself are marked and left out of this run."""
    from jobagent.browser.guards import StopRequested
    from jobagent.browser.pages.job_tracker import applied_job_ids

    try:
        marked = set(apply_repo.mark_applied_by_you(applied_job_ids(session)))
    except (StopRequested, BrowserBlockedError):
        raise
    except Exception as exc:  # noqa: BLE001  a check, not the job: carry on without it
        console.print(f"Couldn't read LinkedIn's Applied list ({type(exc).__name__}): going ahead.", markup=False)
        return rows
    for job_id in sorted(marked):
        console.print(f"Applied by you on LinkedIn: {job_id} (marked; nothing more to do)", markup=False)
    return [r for r in rows if r["job_id"] not in marked]


def _local_today() -> str:
    """Your local day: the daily cap, budget and report all count it (stored times stay UTC)."""
    from jobagent.core.clock import local_today

    return local_today()


EXIT_COOLING = 3  # LinkedIn asked to slow down: the agent pauses browser work and tries again on its own


def _rate_limit_note(exc: BrowserBlockedError) -> str | None:
    """For a LinkedIn rate limit: the plain-words pause message (the session already recorded the cool-down)."""
    from jobagent.browser.guards import PageState

    if exc.detection.state is not PageState.RATE_LIMITED:
        return None
    from jobagent.browser import cooldown

    d = None
    with contextlib.suppress(Exception):
        d = cooldown.active(load_user_context(_uid()).paths.root)
    when = f"until {cooldown.until_text(d)}" if d else "for a while"
    return f"LinkedIn asked to slow down ({exc.detection.reason}); browser work pauses {when}, then tries again."


def _check_browser(uid: str):
    """(state, why) for the daily preflight: ready | unreachable | signed_out | blocked."""
    from jobagent.browser import cooldown
    from jobagent.browser.guards import PageState
    from jobagent.browser.session import open_session
    from jobagent.workflow.daily import BLOCKED, COOLING, READY, SIGNED_OUT, UNREACHABLE

    with contextlib.suppress(Exception):
        if d := cooldown.active(load_user_context(uid).paths.root):
            return COOLING, f"LinkedIn asked to slow down; browser work pauses until {cooldown.until_text(d)}"
    try:
        with open_services(uid) as s, open_session(s.ctx, s.browser, label="daily-check") as session:
            status = session.login_status()
    except BrowserBlockedError as exc:
        return (COOLING, _rate_limit_note(exc)) if _rate_limit_note(exc) else (BLOCKED, str(exc))
    except Exception as exc:  # noqa: BLE001  Chrome not running / profile in use / attach failed
        return UNREACHABLE, str(exc).splitlines()[0][:200]
    if status.logged_in:
        return READY, "signed in"
    if status.detection.state is PageState.RATE_LIMITED:
        return COOLING, f"LinkedIn asked to slow down ({status.detection.reason})"
    return (SIGNED_OUT if status.detection.ok else BLOCKED), status.describe()


def _daily_once(uid: str, log=None) -> int:
    """One daily run with lock, runs row, report and notification. Returns the exit code (0 ok, 2 needs you)."""
    from jobagent.apply import report
    from jobagent.apply.review import ReviewsRepo
    from jobagent.apply.steps import day_summary
    from jobagent.core.notify import notifier
    from jobagent.llm.roles import call_log_path
    from jobagent.memory.repos import RunsRepo
    from jobagent.workflow.daily import DailyLock, RunLocked, daily_notification, run_daily

    log = log or (lambda m: console.print(m, markup=False, highlight=False))
    with open_services(uid) as s:
        ctx = s.ctx
        notify = notifier(ctx.app.notify, ctx.secrets.get, log)
    try:
        with DailyLock(ctx.paths.root / "daily.lock"):
            with open_services(uid) as s:
                runs = RunsRepo(s.ctx, s.conn)
                run_id = runs.start("daily")
            result = None
            try:
                result = run_daily(
                    ctx.app.daily,
                    steps=_daily_steps(uid, log),
                    check_browser=lambda: _check_browser(uid),
                    spent_today=lambda: report.llm_cost(call_log_path(ctx), _local_today()),
                    stop_requested=lambda: (
                        f"stop file present: {ctx.paths.stop_file}" if ctx.paths.stop_file.exists() else None
                    ),
                    log=log,
                )
            finally:
                with open_services(uid) as s:
                    day = _local_today()
                    items = report.attempts(s.conn, s.ctx.user_id, day)
                    counts = {
                        "submitted": sum(a.status == "SUBMITTED" for a in items),
                        "to_review": len(ReviewsRepo(s.ctx, s.conn).list("pending")),
                        "questions": report.open_questions(s.conn, s.ctx.user_id),
                    }
                    text = report.render(
                        day,
                        items,
                        open_questions=counts["questions"],
                        cap=s.ctx.app.run.daily_application_cap,
                        cost_usd=report.llm_cost(call_log_path(s.ctx), day),
                        user_id=s.ctx.user_id,
                        steps=day_summary(s.ctx, s.conn, day),
                    )
                    out = s.ctx.paths.root / "reports" / f"{day}.md"
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_text(text, encoding="utf-8")
                    cost = report.llm_cost(call_log_path(s.ctx), day)
                    RunsRepo(s.ctx, s.conn).finish(
                        run_id,
                        result.status if result else "failed",
                        cost,
                        {**(result.as_dict() if result else {}), **counts},
                    )
    except RunLocked as exc:
        log(f"Skipped: {exc}")
        return 1
    for st in result.steps:
        log(f"  {st.name:16} {st.status:8} {st.detail or json.dumps(st.stats, default=str)[:160]}")
    notify(daily_notification(counts, result))
    log(f"Report: {out}")
    return 2 if result.status == "blocked" else 0


@app.command("ui")
def ui_cmd(
    port: Annotated[int, typer.Option(help="Port on 127.0.0.1.")] = 8765,
    host: Annotated[
        str, typer.Option(help="Interface. Keep 127.0.0.1 (in Docker: 0.0.0.0, published on 127.0.0.1).")
    ] = ("127.0.0.1"),
    daily: Annotated[
        bool, typer.Option("--daily/--no-daily", help="Start the daily run at daily.at from here (no worker needed).")
    ] = True,
) -> None:
    """The local web app and the agent loop; also starts the daily run at daily.at (off: --no-daily)."""
    try:
        import uvicorn

        from jobagent.web.app import create_app
    except ImportError:
        _fail(ValueError("The web UI needs the `ui` extra: uv sync --extra ui"))
    uid = _uid()
    with open_services(uid):  # checks the user exists and migrates the database
        pass
    shown = "localhost" if host in ("127.0.0.1", "0.0.0.0") else host  # 0.0.0.0: Docker, published on localhost
    console.print(f"Job Agent UI: http://{shown}:{port}  (Ctrl-C to stop)")
    uvicorn.run(create_app(uid, daily_schedule=daily), host=host, port=port, log_level="warning")


@app.command("daily")
def daily_cmd() -> None:
    """One daily run now: discover, match, (tailor), send approved, prepare new reviews, report, notify.

    Nothing is sent without your approval (`jobagent review`); questions are parked for you (`questions pending`)."""
    code = _daily_once(_uid())
    if code:
        raise typer.Exit(code)


@app.command("worker")
def worker_cmd(
    now: Annotated[bool, typer.Option("--now", help="Also run once right away.")] = False,
) -> None:
    """Keep running and start the daily run at daily.at (local time), without the web app. `jobagent ui` already
    does this, so don't run both (or start the UI with --no-daily). Ctrl-C to stop."""
    import time
    from datetime import datetime

    from jobagent.workflow.daily import next_run

    uid = _uid()
    if now:
        _daily_once(uid)
    while True:
        with open_services(uid) as s:
            d = s.ctx.app.daily  # settings are re-read every cycle
        when = next_run(d, datetime.now())
        console.print(f"Next daily run: {when:%a %Y-%m-%d %H:%M} (local time)")
        while (left := (when - datetime.now()).total_seconds()) > 0:
            time.sleep(min(left, 60))
        _daily_once(uid)


@schedule_app.command("status")
def schedule_status() -> None:
    """The daily plan, the next start time and the last daily runs."""
    from datetime import datetime

    from jobagent.workflow.daily import next_run

    with open_services(_uid()) as s:
        d = s.ctx.app.daily
        rows = s.conn.execute(
            "SELECT started_at, ended_at, status, cost_usd, stats_json FROM runs WHERE user_id = ? AND kind = 'daily' "
            "ORDER BY started_at DESC LIMIT 5",
            (s.ctx.user_id,),
        ).fetchall()
    days = "weekdays" if d.weekdays_only else "every day"
    console.print(
        f"Daily run: {d.at} {days} (+0-{d.jitter_minutes} min) | discover {d.discover_limit} | "
        f"tailor {d.tailor_limit} | prepare {d.prepare_limit} | budget ${d.max_cost_usd:.2f}/day"
    )
    console.print(f"Next start if `jobagent worker` is running: about {next_run(d, datetime.now()):%a %Y-%m-%d %H:%M}")
    if not rows:
        console.print("No daily runs yet. Try `jobagent daily`.")
        return
    t = Table("started (UTC)", "status", "cost", "sent", "to review", "questions")
    for r in rows:
        st = json.loads(r["stats_json"] or "{}")
        t.add_row(
            r["started_at"],
            r["status"],
            f"${r['cost_usd']:.3f}",
            str(st.get("submitted", "")),
            str(st.get("to_review", "")),
            str(st.get("questions", "")),
        )
    console.print(t)


# ------------------------------------------------------------------- tailor


@app.command("tailor")
def tailor_cmd(
    job_id: Annotated[str, typer.Argument(help="Saved job id.")],
    cover_letter: Annotated[bool, typer.Option("--cover-letter", help="Also write a cover letter.")] = False,
    max_cost: Annotated[float, typer.Option(help="Stop when this run's model cost reaches this many USD.")] = 0.5,
) -> None:
    """Tailor your resume to one job: reorder and reword, never invent. Optional; apply works without it."""
    from jobagent.llm.usage import BudgetExceededError
    from jobagent.memory.repos import RunsRepo
    from jobagent.profile.store import load_profile
    from jobagent.search.repo import JobsRepo
    from jobagent.tailoring.build import TailorError, tailor_resume

    try:
        with open_services(_uid()) as s:
            job = JobsRepo(s.ctx, s.conn).get(job_id)
            if job is None:
                _fail(ValueError(f"No saved job {job_id}."))
            profile = load_profile(s.ctx)
            if profile is None:
                _fail(ValueError("No profile yet. Run `jobagent profile import-resume FILE`."))
            lm = build_lm(s.ctx, "judge", budget_usd=max_cost)
            console.print(f"Tailoring for {job['title']} - {job['company']} with {lm.model} (cost cap ${max_cost:.2f})")
            runs = RunsRepo(s.ctx, s.conn)
            run_id = runs.start("tailor")
            status, res = "failed", None
            try:
                res = tailor_resume(
                    s.ctx,
                    s.conn,
                    lm=lm,
                    profile=profile,
                    job=job,
                    settings=s.ctx.app.tailoring,
                    resume_settings=s.ctx.app.resume,
                    cover_letter=cover_letter,
                )
                status = "done"
            except BudgetExceededError as exc:
                status = "budget_exceeded"
                console.print(f"[yellow]Stopped:[/yellow] {exc}")
            except TailorError as exc:
                console.print(f"[red]Could not tailor:[/red] {exc}  Apply will use your base resume.")
            finally:
                runs.finish(run_id, status, lm.usage.cost_usd, {"job_id": job_id, **(res.counts() if res else {})})
            if res:
                _print_tailor_summary(res.counts(), res.gaps, res.notes, res.invented)
                console.print(f"Resume: {res.resume_pdf or res.resume_docx}")
                if res.cover_letter:
                    console.print(f"Cover letter: {res.cover_letter}")
                if not res.render_ok:
                    console.print("[yellow]The PDF did not render cleanly; apply will use your base resume.[/yellow]")
                console.print(f"cost ${lm.usage.cost_usd:.3f} | see `jobagent tailored show {job_id}`")
    except (ConfigError, ValueError) as exc:
        _fail(exc)


def _print_tailor_summary(counts: dict, gaps: list[str], notes: list[str], invented: int) -> None:
    console.print(" | ".join(f"{k} {v}" for k, v in counts.items()))
    if invented:
        console.print(f"[yellow]{invented} rewrite(s) added facts and were put back to your original wording.[/yellow]")
    for g in gaps:
        console.print(f"  gap (not added - only you can fill it): {g}", markup=False)
    for n in notes:
        console.print(f"  note: {n}", markup=False)


@tailored_app.command("show")
def tailored_show(
    job_id: str,
    diff: Annotated[bool, typer.Option(help="Also show the text diff against your base resume.")] = True,
) -> None:
    """What tailoring changed for a job, and why."""
    from jobagent.profile.schema import Profile
    from jobagent.profile.store import load_profile
    from jobagent.tailoring.build import load_change_log, tailored_dir, text_diff

    with open_services(_uid()) as s:
        log = load_change_log(s.ctx, job_id)
        if log is None:
            _fail(ValueError(f"No tailored resume for job {job_id}. Run `jobagent tailor {job_id}`."))
        _print_tailor_summary(log["counts"], log["gaps"], log["notes"], log["invented_before_revert"])
        console.print(f"Resume: {log['resume_pdf'] or log['resume_docx']}")
        if log.get("cover_letter"):
            console.print(f"Cover letter: {log['cover_letter']}")
        if log.get("rating"):
            console.print(f"Your rating: {log['rating']['value']} {log['rating'].get('note') or ''}")
        t = Table("kind", "status", "sources", "text", "why")
        for c in log["changes"]:
            if c["status"] != "original":
                t.add_row(c["kind"], c["status"], ",".join(c["source_ids"]), c["final"] or "", c["reason"])
        console.print(t)
        tp_path = tailored_dir(s.ctx, job_id) / "tailored_profile.json"
        base = load_profile(s.ctx)
        if diff and base is not None and tp_path.is_file():
            tp = Profile.model_validate_json(tp_path.read_text(encoding="utf-8"))
            for line in text_diff(base, tp, s.ctx.app.resume):
                colour = "green" if line.startswith("+") else "red" if line.startswith("-") else "dim"
                console.print(f"[{colour}]{escape(line)}[/{colour}]", highlight=False)


@tailored_app.command("rate")
def tailored_rate(
    job_id: str,
    rating: Annotated[str, typer.Argument(help="better | same | worse")],
    note: Annotated[str, typer.Option(help="Why.")] = "",
) -> None:
    """Rate a tailored resume. 'worse' stops apply from using it; 'better' teaches the rewriter."""
    from jobagent.tailoring.build import rate

    try:
        with open_services(_uid()) as s:
            ex_id = rate(s.ctx, s.conn, job_id, rating, note)
    except ValueError as exc:
        _fail(exc)
    msg = {"worse": "Apply will use your base resume for this job.", "same": "Saved."}.get(rating, "Saved.")
    console.print(msg + (f" Added training example {ex_id}." if ex_id else ""))


def _offline_qa(s):
    from jobagent.config import load_preferences
    from jobagent.llm.offline import OfflineLM
    from jobagent.profile.store import load_profile
    from jobagent.qa.pipeline import QAContext

    return QAContext(
        ctx=s.ctx,
        conn=s.conn,
        preferences=load_preferences(s.ctx.paths.preferences),
        profile=load_profile(s.ctx),
        fast_lm=OfflineLM(),
        judge_lm=OfflineLM(),
        embedder=None,
    )


def _load_prefs_or_none(s):
    from jobagent.config import load_preferences

    try:
        return load_preferences(s.ctx.paths.preferences)
    except (ConfigError, ValueError):
        return None


def _target_resume(s, prefs, job: dict) -> Path | None:
    """The resume file set on the job target that found this job, if it's still in your resumes folder."""
    from jobagent.search.repo import job_target

    t = prefs.target(job_target(job)) if prefs else None
    if not t or not t.resume:
        return None
    f = s.ctx.paths.resumes / Path(t.resume).name
    return f if f.is_file() else None


def _base_resume(s) -> Path | None:
    from jobagent.profile.store import load_profile
    from jobagent.resume.render import file_stem

    profile = load_profile(s.ctx)
    if profile is None:
        return None
    pdf = s.ctx.paths.resumes / "rendered" / f"{file_stem(profile, s.ctx.app.resume)}.pdf"
    return pdf if pdf.is_file() else None


def _qa_cost(qa) -> float:
    return sum(getattr(getattr(lm, "usage", None), "cost_usd", 0.0) or 0.0 for lm in (qa.fast_lm, qa.judge_lm))


def _print_apply_result(out: dict) -> None:
    colours = {"SUBMITTED": "bold green", "HELD": "green", "WAITING_FOR_USER": "yellow"}
    colour = colours.get(out.get("result", ""), "red")
    console.print(f"[{colour}]{out.get('result')}[/{colour}] {out.get('reason', '')}", highlight=False)
    for a in out.get("answers", []):
        console.print(f"  {a['question'] or a['type']}: {a['value']}  [{a['source']}]", markup=False)
    if out.get("screenshot"):
        console.print(f"  screenshot: {out['screenshot']}")


@notify_app.command("test")
def notify_test() -> None:
    """Send a test notification through every channel set up ([notify] in settings.toml, .env)."""
    from jobagent.core.notify import Notification, active_channels, notifier

    with open_services(_uid()) as s:
        n = s.ctx.app.notify
        channels = active_channels(n, s.ctx.secrets.get)
        console.print(f"Channels: {', '.join(channels) or 'none'}  (setting: {n.channels}, when: {n.when})")
        if not channels:
            console.print("Nothing to send to: set NOTIFY_URL or TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID in .env.")
            raise typer.Exit(1)
        note = Notification("Job Agent: test", "Notifications work. Click to open the web UI.", path="/")
        sent = notifier(n, s.ctx.secrets.get, lambda m: console.print(m, markup=False), force=True)(note)
    for name, ok in sent.items():
        console.print(f"  {name}: {'[green]sent[/green]' if ok else '[red]not sent[/red]'}")
    if not all(sent.values()):
        raise typer.Exit(1)


@questions_app.command("pending")
def questions_pending() -> None:
    """Questions you skipped during apply. Answer them with `jobagent ask`, then run `jobagent apply` again."""
    from jobagent.apply.repo import ApplyRepo

    with open_services(_uid()) as s:
        rows = ApplyRepo(s.ctx, s.conn).pending()
    if not rows:
        console.print("No pending questions.")
        return
    t = Table("job", "question", "type", "options", "best guess")
    for r in rows:
        f = json.loads(r["field_json"])
        t.add_row(
            r["job_id"] or "",
            f["label"],
            f["type"],
            " | ".join(f.get("options", [])),
            json.loads(r["best_guess_json"] or "null") or "",
        )
    console.print(t)


@questions_app.command("key-answers")
def questions_key_answers(
    max_calls: Annotated[int, typer.Option(help="At most this many classifier calls.")] = 300,
) -> None:
    """Give a question type to saved answers that have none, so reworded copies of a question are reused."""
    from jobagent.app import build_qa
    from jobagent.qa.pipeline import key_answers

    with open_services(_uid()) as s:
        qa = build_qa(s, embeddings=False)
        before = len(qa.answers.unkeyed())
        out = key_answers(qa, max_calls=max_calls)
    console.print(
        f"Typed {out['keyed']} of {before} answers ({out['model_calls']} classifier calls, {out['failed']} failed)."
    )


@questions_app.command("suggest")
def questions_suggest(
    limit: Annotated[int, typer.Option(help="At most this many different questions.")] = 30,
) -> None:
    """Draft a suggested answer for waiting questions that have none, from your profile and past answers.
    Suggestions are only shown pre-filled on the Questions page: nothing is used until you save it."""
    from jobagent.app import build_qa
    from jobagent.apply.repo import ApplyRepo
    from jobagent.browser.forms import ExtractedField, to_form_field
    from jobagent.qa.pipeline import answer_question
    from jobagent.qa.suggest import history_suggestion
    from jobagent.qa.types import JobContext
    from jobagent.search.repo import JobsRepo

    with open_services(_uid()) as s:
        repo, jobs = ApplyRepo(s.ctx, s.conn), JobsRepo(s.ctx, s.conn)
        groups: dict[tuple[str, str], list[dict]] = {}
        for r in repo.pending():
            if json.loads(r["best_guess_json"] or "null"):
                continue
            f = json.loads(r["field_json"])
            groups.setdefault((" ".join((f.get("label") or "").lower().split()), f.get("type") or ""), []).append(r)
        if not groups:
            console.print("Every waiting question already has a suggestion (or none are waiting).")
            return
        qa = build_qa(s)
        made = none = 0
        keys = ExtractedField.__dataclass_fields__
        for rows in list(groups.values())[:limit]:
            f = json.loads(rows[0]["field_json"])
            fld = to_form_field(ExtractedField(**{k: v for k, v in f.items() if k in keys}))
            if hit := history_suggestion(qa, fld):  # your own earlier answers first: no model call
                for r in rows:
                    repo.set_guess(r["id"], hit[0], hit[1])
                made += 1
                console.print(f"  {f.get('label')!r}: {hit[0][:80]!r} ({hit[1]})", markup=False)
                continue
            job = jobs.get(rows[0]["job_id"]) if rows[0]["job_id"] else None
            ctx = JobContext(job["company"], job["title"], job["description"], job["job_id"]) if job else None
            try:
                res = answer_question(qa, fld, ctx)
            except Exception as exc:  # noqa: BLE001  one question must not stop the rest
                console.print(f"  {f.get('label')!r}: no suggestion ({type(exc).__name__}: {exc})", markup=False)
                none += 1
                continue
            guess = res.value if res.value is not None else res.best_guess
            if guess:
                note = f"Suggested by the model from your profile: {res.reason}".strip()
                for r in rows:
                    repo.set_guess(r["id"], str(guess), note)
                made += 1
                console.print(f"  {f.get('label')!r}: suggested {str(guess)[:80]!r}", markup=False)
            else:
                none += 1
                console.print(f"  {f.get('label')!r}: nothing in your profile bears on it ({res.reason})", markup=False)
        console.print(f"Done: {made} suggestion(s), {none} without one. Check them on the Questions page.")


# ------------------------------------------------------------------- profile


@profile_app.command("import-resume")
def profile_import_resume(
    file: Path,
    yes: Annotated[bool, typer.Option("--yes", help="Replace the current profile without asking.")] = False,
) -> None:
    """Parse a resume (.docx/.pdf/.txt) into profile.json. Shows checks and the diff before saving."""
    try:
        with open_services(_uid()) as s:
            lm = build_lm(s.ctx, get_spec("resume_parser").role)
            console.print(f"Parsing {file.name} with {lm.model} ...")
            imp = parse_resume(s.ctx, s.conn, file, lm=lm)
            _print_profile_summary(imp.profile)
            r = imp.report
            console.print(
                f"\nVerbatim check: {r.checked - len(r.not_in_text)}/{r.checked} facts found in the resume text."
            )
            for item in r.not_in_text:
                console.print(f"  [yellow]NOT IN TEXT[/yellow] {item}")
            for line in r.missed_lines:
                console.print(f"  [yellow]NOT CAPTURED[/yellow] {line}")
            console.print(f"usage={lm.usage.as_dict()}")
            if not imp.changed:
                console.print("Profile unchanged; nothing to save.")
                return
            if imp.previous is not None:
                console.print("\n[bold]Changes against the current profile:[/bold]")
                for line in imp.diff():
                    console.print(line, markup=False, highlight=False)
                if not yes and not typer.confirm("Replace the current profile?", default=False):
                    console.print("Kept the current profile.")
                    return
            path = save_import(s.ctx, imp)
            console.print(f"\nSaved {path} (not yet reviewed). Check it, then run `jobagent profile approve`.")
    except (ConfigError, ValueError, NeedsReviewError) as exc:
        _fail(exc)


@profile_app.command("apply-extras")
def profile_apply_extras(
    yes: Annotated[bool, typer.Option("--yes", help="Write without asking.")] = False,
) -> None:
    """Rebuild profile.json from your imported resume plus profile_extras.yaml (your corrections and additions)."""
    import difflib

    from jobagent.profile.extras import TEMPLATE, ExtrasError, extras_path

    try:
        with open_services(_uid()) as s:
            path = extras_path(s.ctx)
            if not path.exists():
                path.write_text(TEMPLATE, encoding="utf-8")
                console.print(f"Created {path}. Add your corrections there, then run this command again.")
                return
            new, current = rebuild_profile(s.ctx)
            old_lines = json.dumps(current.content() if current else {}, indent=2, ensure_ascii=False).splitlines()
            new_lines = json.dumps(new.content(), indent=2, ensure_ascii=False).splitlines()
            diff = list(
                difflib.unified_diff(
                    old_lines, new_lines, "profile.json (current)", "profile.json (new)", lineterm="", n=1
                )
            )
            if not diff:
                console.print("profile.json already matches your resume plus extras.")
                return
            for line in diff:
                console.print(line, markup=False, highlight=False)
            if not yes and not typer.confirm("Write these changes to profile.json?", default=False):
                console.print("Kept the current profile.")
                return
            console.print(f"Saved {save_profile(s.ctx, new)}")
    except (ConfigError, ValueError, ExtrasError) as exc:
        _fail(exc)


@profile_app.command("fill-linkedin")
def profile_fill_linkedin(item: Annotated[str, typer.Argument(help="Difference id from the Resume page.")]) -> None:
    """Open LinkedIn's edit form for one resume item in Job Agent Chrome and fill it in. Never clicks Save."""
    from jobagent.browser.chrome import ChromeError, fill_form
    from jobagent.profile.compare import edit_form, find
    from jobagent.profile.linkedin import load_linkedin

    try:
        with open_services(_uid()) as s:
            synced = load_linkedin(s.ctx)
            if synced is None or not synced[0].file:
                _fail(ValueError("Read your LinkedIn profile first (Resume page: Read LinkedIn)."))
            it = find(s.ctx, item)
            if it["resume"] is None:
                _fail(ValueError("Only on LinkedIn: there's nothing from your resume to put there."))
            form = edit_form(it, synced[0].file)
            console.print(f"Opening {form['url']} in Job Agent Chrome for: {it['label']}")
            run = s.ctx.app.run
            res = fill_form(
                s.ctx.app.browser.cdp_url,
                form["url"],
                form["fields"],
                pause=(run.min_action_delay_s / 2, max(run.min_action_delay_s, run.max_action_delay_s / 2)),
            )
    except (ConfigError, ValueError, ChromeError) as exc:
        _fail(exc)
    if res.problem:
        console.print(f"[yellow]{res.problem}[/yellow]")
    if res.filled:
        console.print("Filled: " + ", ".join(res.filled))
    if res.missed:
        console.print("Couldn't find these fields; type them yourself: " + ", ".join(res.missed))
    if form.get("dates"):
        console.print(f"Set the dates yourself: {form['dates']}")
    if form.get("note"):
        console.print(form["note"])
    console.print("Nothing is saved on LinkedIn until you click Save there.")


@profile_app.command("sync")
def profile_sync(
    yes: Annotated[bool, typer.Option("--yes", help="Replace the last LinkedIn sync without asking.")] = False,
) -> None:
    """Read your own LinkedIn profile (read-only) into profile_sources/linkedin.json. Does not change profile.json."""
    from jobagent.browser.guards import StopRequested
    from jobagent.browser.pages.own_profile import OwnProfilePage
    from jobagent.browser.session import open_session
    from jobagent.profile.linkedin import normalize_snapshot, save_sync, unchanged_since_last_sync

    try:
        with open_services(_uid()) as s:
            console.print("Reading your LinkedIn profile (read-only, human-paced) ...")
            with open_session(s.ctx, s.browser, label="profile-sync") as session:
                page = OwnProfilePage(session, on_section=lambda n, c: console.print(f"  {n}: {c} chars"))
                snapshot = page.read()
            if unchanged_since_last_sync(s.ctx, snapshot):
                console.print("LinkedIn profile unchanged since the last sync; nothing to do.")
                return
            lm = build_lm(s.ctx, get_spec("profile_normalizer").role)
            console.print(f"Normalizing with {lm.model} ...")
            sync = normalize_snapshot(s.ctx, s.conn, snapshot, lm=lm)
            _print_profile_summary(sync.parsed)
            r = sync.report
            console.print(f"\nVerbatim check: {r.checked - len(r.not_in_text)}/{r.checked} facts found on the page.")
            for item in r.not_in_text:
                console.print(f"  [yellow]NOT ON PAGE[/yellow] {item}")
            for line in r.missed_lines:
                console.print(f"  [yellow]NOT CAPTURED[/yellow] {line}")
            console.print(f"usage={lm.usage.as_dict()}")
            if sync.previous is not None and sync.changed:
                console.print("\n[bold]Changes since the last sync:[/bold]")
                for line in sync.diff():
                    console.print(line, markup=False, highlight=False)
                if not yes and not typer.confirm("Replace the last LinkedIn sync?", default=False):
                    console.print("Kept the last sync.")
                    return
            for path in save_sync(s.ctx, sync):
                console.print(f"Saved {path}")
            console.print("profile.json (from your resume) is unchanged; the LinkedIn sync is kept separately.")
    except BrowserBlockedError as exc:
        if note := _rate_limit_note(exc):
            console.print(note, markup=False)
            raise typer.Exit(EXIT_COOLING) from None
        console.print(f"[red]Stopped:[/red] {exc}")
        for path in exc.evidence:
            console.print(f"  evidence: {path}")
        raise typer.Exit(2) from None
    except (ConfigError, ValueError, NeedsReviewError, StopRequested) as exc:
        _fail(exc)


@resume_app.command("render")
def resume_render(
    out: Annotated[Path | None, typer.Option(help="Output folder (default: your resumes/rendered folder).")] = None,
    pdf: Annotated[bool, typer.Option("--pdf/--no-pdf", help="Also write a PDF.")] = True,
) -> None:
    """Render an ATS-friendly resume from profile.json and check that an ATS can read every fact back."""
    from jobagent.resume.render import render_resume

    try:
        with open_services(_uid()) as s:
            p = load_profile(s.ctx)
            if p is None:
                _fail(ValueError("No profile yet. Run `jobagent profile import-resume <file>`."))
            if not p.reviewed_at:
                console.print("[yellow]Note:[/yellow] profile.json is not approved yet (`jobagent profile approve`).")
            out_dir = out or (s.ctx.paths.resumes / "rendered")
            res = render_resume(p, out_dir, s.ctx.app.resume, pdf=pdf)
    except (ConfigError, ValueError) as exc:
        _fail(exc)
    for path in (res.docx, res.pdf):
        if path is None:
            continue
        r = res.reports[path.name]
        missing = res.missing_skills[path.name]
        found = r.checked - len(r.not_in_text)
        color = "green" if not r.not_in_text and not missing else "yellow"
        console.print(f"[{color}]{path}[/{color}]: {found}/{r.checked} facts readable, skills missing: {len(missing)}")
        for item in r.not_in_text:
            console.print(f"  [yellow]NOT READABLE[/yellow] {item}")
        for skill in missing:
            console.print(f"  [yellow]SKILL MISSING[/yellow] {skill}")
    if not res.ok:
        raise typer.Exit(1)


def _print_profile_summary(p) -> None:
    console.print(f"\n[bold]{p.name}[/bold] - {p.headline or ''}")
    c = p.contact
    console.print(f"{c.email or '-'} | {c.phone or '-'} | {c.location or '-'} | {c.linkedin_url or '-'}")
    if c.work_status:
        console.print(f"Work status: {c.work_status}")
    t = Table("#", "title", "company", "dates", "location", "bullets", "skills")
    for i, e in enumerate(p.experience):
        t.add_row(
            str(i),
            e.title,
            e.company,
            f"{e.start or '?'} - {e.end or '?'}",
            e.location or "",
            str(len(e.bullets)),
            str(len(e.skills)),
        )
    console.print(t)
    for ed in p.education:
        console.print(f"Education: {ed.degree or ''}, {ed.school} ({ed.start or '?'} - {ed.end or '?'})")
    console.print(
        f"Summary items: {len(p.summary)} | skills: {len(p.skills)} | certifications/courses: {len(p.certifications)} "
        f"| languages: {', '.join(p.languages) or '-'} | activities: {len(p.activities)} "
        f"| other sections: {', '.join(p.other_sections) or '-'}"
    )


@profile_app.command("show")
def profile_show(
    as_json: Annotated[bool, typer.Option("--json", help="Print the full profile.json.")] = False,
) -> None:
    """Show the current profile."""
    try:
        with open_services(_uid()) as s:
            p = load_profile(s.ctx)
            if p is None:
                _fail(ValueError("No profile yet. Run `jobagent profile import-resume <file>`."))
            if as_json:
                console.print_json(p.model_dump_json())
                return
            _print_profile_summary(p)
            for k, info in p.source_info.items():
                console.print(f"Source {k}: {info.file} imported {info.imported_at} by {info.model}")
            console.print(f"Reviewed: {p.reviewed_at or 'no - run `jobagent profile approve` after checking it'}")
    except ConfigError as exc:
        _fail(exc)


@profile_app.command("approve")
def profile_approve() -> None:
    """Mark the current profile as reviewed by you."""
    try:
        with open_services(_uid()) as s:
            p = approve_profile(s.ctx)
            console.print(f"Profile approved at {p.reviewed_at}.")
    except (ConfigError, ValueError) as exc:
        _fail(exc)


# ------------------------------------------------------------------- answers


def _print_result(res) -> None:
    status = "[green]FILL[/green]" if res.value is not None else "[yellow]ASK YOU[/yellow]"
    console.print(f"{status} key={res.canonical_key} category={res.category} step={res.trace.get('step')}")
    if res.value is not None:
        console.print(f"  Answer: {res.value}", markup=False)
    elif res.best_guess:
        console.print(f"  Best guess: {res.best_guess}", markup=False)
    console.print(
        f"  source={res.source} confidence={res.confidence:.2f} evidence={', '.join(res.evidence) or '-'}",
        markup=False,
    )
    if res.reason:
        console.print(f"  Why: {res.reason}", markup=False)


@app.command("ask")
def ask(
    question: str,
    field_type: Annotated[str, typer.Option("--type", help="text|textarea|number|select|radio|checkbox")] = "text",
    option: Annotated[list[str] | None, typer.Option("--option", "-o", help="A choice (repeat)")] = None,
    company: Annotated[str | None, typer.Option(help="Job's company, for context")] = None,
    title: Annotated[str | None, typer.Option(help="Job's title, for context")] = None,
    save: Annotated[bool, typer.Option(help="Ask you when needed and remember your answer.")] = True,
) -> None:
    """Answer one screening question the way an application would (design 4.4)."""
    from jobagent.core.interfaces import Question
    from jobagent.qa.pipeline import answer_question, record_user_answer
    from jobagent.qa.types import FormField, JobContext, map_to_field

    try:
        with open_services(_uid()) as s:
            qa = build_qa(s)
            if qa.profile is None:
                console.print(
                    "[yellow]No profile yet[/yellow]: answers can only come from your fixed and past answers."
                )
            fld = FormField(question, field_type, tuple(option or ()))  # type: ignore[arg-type]
            job = JobContext(company=company, title=title)
            res = answer_question(qa, fld, job)
            _print_result(res)
            usage = {k: round(lm.usage.cost_usd, 4) for k, lm in (("fast", qa.fast_lm), ("judge", qa.judge_lm))}
            console.print(f"  cost_usd={usage}")
            if res.value is not None or not save:
                return
            final = None
            guess = map_to_field(res.best_guess, fld)
            if guess is not None and typer.confirm(f"Use the best guess '{guess}'?", default=True):
                final = guess
            if final is None:
                raw = s.channel.ask(Question(prompt=question, options=fld.options, best_guess=res.best_guess))
                final = map_to_field(raw, fld) if raw else None
                if raw and final is None:
                    _fail(ValueError(f"'{raw}' doesn't fit this field."))
            if final is None:
                console.print("Skipped; nothing saved.")
                return
            ans_id = record_user_answer(qa, fld, res, final, job=job)
            console.print(f"Saved to your answer memory ({ans_id}). Next time this is answered without asking.")
    except (ConfigError, ValueError) as exc:
        _fail(exc)


@answers_app.command("list")
def answers_list() -> None:
    """Your remembered answers."""
    from jobagent.qa.memory import AnswersRepo

    with open_services(_uid()) as s:
        t = Table("id", "key", "question", "answer", "source", "approved")
        for a in AnswersRepo(s.ctx, s.conn).list(include_job_only=True):
            t.add_row(
                a.id, a.canonical_key or "", a.question_raw[:60], a.answer[:50], a.source, "yes" if a.approved else "no"
            )
        console.print(t)


@answers_app.command("delete")
def answers_delete(answer_id: str) -> None:
    """Forget one remembered answer."""
    from jobagent.qa.memory import AnswersRepo

    with open_services(_uid()) as s:
        ok = AnswersRepo(s.ctx, s.conn).delete(answer_id)
        console.print("Deleted." if ok else f"No answer {answer_id} for user {_uid()}.")


@answers_app.command("draft")
def answers_draft(
    out: Annotated[Path, typer.Option(help="YAML file to write")] = Path("seed-answers.yaml"),
) -> None:
    """Propose answers to the common questions in the catalog, for you to review and import."""
    from jobagent.qa.seed import draft_answers, write_draft

    try:
        with open_services(_uid()) as s:
            qa = build_qa(s, embeddings=False)
            if qa.profile is None:
                _fail(ValueError("Import your resume first: `jobagent profile import-resume <file>`."))
            entries = draft_answers(qa)
            path = out if out.is_absolute() else s.ctx.paths.root / out
            write_draft(entries, path)
            auto = sum(e["status"] == "auto" for e in entries)
            cost = qa.fast_lm.usage.cost_usd + qa.judge_lm.usage.cost_usd
            console.print(f"Wrote {len(entries)} questions ({auto} answered, {len(entries) - auto} need you) to {path}")
            console.print(f"cost_usd={cost:.4f}. Edit the file, then run `jobagent answers import {path}`.")
    except (ConfigError, ValueError) as exc:
        _fail(exc)


@answers_app.command("import")
def answers_import(file: Path) -> None:
    """Save your reviewed answers to memory and as training examples."""
    from jobagent.qa.seed import import_answers

    try:
        with open_services(_uid()) as s:
            counts = import_answers(build_qa(s), file)
            console.print(
                f"Saved {counts['saved']} answers, skipped {counts['skipped']}, added {counts['examples']} examples."
            )
    except (ConfigError, ValueError, OSError) as exc:
        _fail(exc)


@examples_app.command("seed")
def examples_seed(module: str) -> None:
    """Built-in seed examples. Supported: question_classifier (from the question catalog)."""
    from jobagent.qa.pipeline import _known_keys
    from jobagent.qa.seed import seed_classifier_examples

    if module != "question_classifier":
        _fail(ValueError("Only question_classifier has built-in seed examples; use `answers draft` for answers."))
    with open_services(_uid()) as s:
        qa = build_qa(s, embeddings=False)
        n = seed_classifier_examples(s.ctx, s.conn, _known_keys(qa))
        console.print(f"Added {n} examples; {ExamplesRepo(s.ctx, s.conn).count(module)} in total for {module}.")


if __name__ == "__main__":
    app()
