"""A sandbox web UI with made-up jobs and reviews, for working on the web app without your real data.

    python scripts/ui_sandbox.py [folder]     # then http://localhost:8799/app/

Everything lives in a throwaway folder (default: your temp folder); data/app.db is never opened. Buttons that would
start a run (Send approved, Prepare, Run daily) start nothing here.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import threading
from pathlib import Path

import uvicorn

from jobagent.apply.repo import ApplyRepo
from jobagent.apply.review import ReviewsRepo, build_packet
from jobagent.core.user_context import create_user_files, load_user_context
from jobagent.memory.db import connect
from jobagent.memory.repos import RunsRepo, UsersRepo
from jobagent.profile.schema import ParsedExperience, ParsedResume, SourceInfo, from_resume
from jobagent.profile.store import save_profile
from jobagent.search.models import JobPosting
from jobagent.search.repo import JobsRepo
from jobagent.web.app import create_app

JOBS = [
    ("Senior Software Engineer", "Northwind", 82),
    ("Staff Engineer, Platform", "Contoso", 76),
    ("AI Engineer", "Fabrikam", 68),
    ("Software Architect", "Tailspin", 64),
    ("Backend Engineer", "Litware", 61),
    ("ML Platform Engineer", "Adatum", 58),
    ("Principal Engineer", "Proseware", 55),
    ("Data Engineer", "Wingtip", 52),
]
STEPS = [("search", "18 new jobs"), ("match", "8 need your call"), ("submit", "3 sent"), ("prepare", "2 to review")]


def seed(root: Path) -> None:
    if root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True)
    (root / ".env").write_text(
        "JOBAGENT_LLM_JUDGE=anthropic/claude-opus-5-5\nJOBAGENT_LLM_FAST=anthropic/claude-haiku-5-5\n"
        "ANTHROPIC_API_KEY=sandbox\n",
        encoding="utf-8",
    )
    ctx = load_user_context("demo", root)
    conn = connect(ctx.db_path)
    UsersRepo(conn).ensure("demo")
    create_user_files(ctx, root)
    parsed = ParsedResume(
        name="Sam Example",
        contact={"email": "sam@example.com", "location": "Vancouver, BC"},
        skills=["Python", "Kafka", "AWS", "Go"],
        experience=[
            ParsedExperience(
                company="Northwind",
                title="Software Architect",
                start="January 2020",
                end="Present",
                current=True,
                bullets=["Designed event-driven services in Python and Kafka."],
                skills=["Python", "Kafka", "AWS"],
            )
        ],
    )
    save_profile(ctx, from_resume(parsed, SourceInfo(kind="resume", imported_at="2026-12-07")))
    # a made-up LinkedIn copy that differs a little, for the Resume page's comparison
    src = ctx.paths.profile_sources
    src.mkdir(parents=True, exist_ok=True)
    (src / "resume.json").write_text(
        json.dumps({"info": {"kind": "resume", "imported_at": "2026-12-07"}, "resume": parsed.model_dump()}),
        encoding="utf-8",
    )
    linkedin = parsed.model_copy(deep=True)
    linkedin.skills = ["Python", "Kafka", "AWS", "Terraform"]
    linkedin.experience[0].start = "March 2020"
    linkedin.experience.append(
        ParsedExperience(company="Contoso", title="Software Engineer", start="2015", end="2019", bullets=["APIs."])
    )
    linkedin.certifications = ["AWS Certified Solutions Architect"]
    url = "https://www.linkedin.com/in/sam-example/"
    info = {"kind": "linkedin", "file": url, "imported_at": "2026-12-12T18:00:00+00:00"}
    (src / "linkedin.json").write_text(json.dumps({"info": info, "linkedin": linkedin.model_dump()}), encoding="utf-8")
    jobs = JobsRepo(ctx, conn)
    for i, (title, company, score) in enumerate(JOBS):
        jid = str(5000 + i)
        posting = JobPosting(
            job_id=jid,
            url=f"https://www.linkedin.com/jobs/view/{jid}/",
            title=title,
            company=company,
            easy_apply=True,
            location="Vancouver, BC",
            workplace_type=["hybrid", "remote", "onsite"][i % 3],
            posted_at=f"Posted {i % 4} days ago",
            description=f"{title} at {company}. Python, distributed systems, cloud.\n\nResponsibilities: build things.",
        )
        jobs.save(posting, status="DISCOVERED")
        result = {
            "decision": "review",
            "score": score,
            "summary": f"Good overlap with your {title.split()[0].lower()} experience; some gaps.",
            "strengths": [{"point": "Python and cloud experience"}, {"point": "Led platform teams"}],
            "gaps": [{"requirement": "Kubernetes operators", "must_have": False}],
        }
        conn.execute(
            "UPDATE jobs SET status = 'NEEDS_REVIEW', match_score = ?, match_json = ? WHERE user_id = ? AND job_id = ?",
            (score, json.dumps({"result": result}), "demo", jid),
        )
    conn.commit()
    repo = ApplyRepo(ctx, conn)
    for jid, title in (("6001", "Platform Engineer"), ("6002", "Site Reliability Engineer")):
        url = f"https://www.linkedin.com/jobs/view/{jid}/"
        jobs.save(
            JobPosting(job_id=jid, url=url, title=title, company="Acme", easy_apply=True, description="x"),
            status="DISCOVERED",
        )
        conn.execute("UPDATE jobs SET status = 'READY_TO_SUBMIT' WHERE user_id = ? AND job_id = ?", ("demo", jid))
        conn.commit()
        app_id = repo.start(jid, "prepare")
        answers = [
            {"question": "Years of Python?", "type": "number", "value": "8", "source": "user", "action": "fill"},
            {
                "question": "Why this role?",
                "type": "textarea",
                "value": "I build reliable platforms.",
                "source": "llm_inferred",
                "confidence": 0.7,
                "action": "fill",
            },
        ]
        repo.finish(app_id, result="AWAITING_APPROVAL: ready for your review", answers=answers)
        state = {"job_id": jid, "job": {"title": title, "company": "Acme", "url": url}, "answers": answers}
        needs = ["Why this role?: written by the model"]
        packet = build_packet(state, resume=None, tailored=False, needs_review=needs, screenshot=None)
        ReviewsRepo(ctx, conn).create(jid, app_id, packet)
    runs = RunsRepo(ctx, conn)
    rid = runs.start("daily")
    steps = [{"name": n, "status": "done", "detail": d, "stats": {}} for n, d in STEPS]
    runs.finish(rid, "done", 0.42, {"submitted": 3, "to_review": 2, "questions": 0, "browser": "ok", "steps": steps})
    from jobagent.qa.memory import AnswersRepo
    from jobagent.qa.types import FormField

    answers = AnswersRepo(ctx, conn)
    yn = ("Yes", "No")
    answers.add(
        FormField("Do you have .NET/C# experience?", "radio", yn), "has_skill:csharp", "Yes", "user", approved=True
    )
    answers.add(
        FormField("How did you hear about this job?", "text"), "heard_about_us", "LinkedIn", "user", approved=True
    )
    answers.add(
        FormField("Which office work arrangements would you consider?", "select", ("Remote", "Hybrid", "On-site")),
        "workplace_ok",
        "Hybrid",
        "user",
        approved=True,
    )
    answers.add(
        FormField("Why do you want to work here?", "textarea"),
        "why_interested",
        "I like building reliable platforms that teams can trust, and this role is a good fit.",
        "user",
        approved=True,
    )
    answers.add(
        FormField("Were you referred by a current Acme employee?", "radio", yn),
        None,
        "No",
        "user",
        approved=True,
        company="Acme",
        job_id="1001",
        job_only=True,
    )
    conn.close()


class _Done:  # a "background run" that has already finished
    returncode = 0

    def poll(self) -> int:
        return 0

    def wait(self) -> int:
        return 0


def no_spawn(args: list[str], log: Path, env: dict[str, str]) -> _Done:
    log.write_text("sandbox: nothing runs here\n", encoding="utf-8")
    return _Done()


if __name__ == "__main__":
    folder = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.gettempdir()) / "jobagent-ui-sandbox"
    seed(folder)
    print("Sandbox UI: http://localhost:8799/app/  (made-up data in", folder, ")")
    app = create_app("demo", folder, spawn=no_spawn, new_ui=True)
    # the agent loop on made-up data: its "commands" end at once and change nothing (docs/workflow/16-agent-loop.md)
    agent = app.state.runner.agent
    agent.ctx.app.agent.hours = "00:00-23:59"
    agent.runner._chrome_up = lambda: True
    threading.Thread(target=agent.run_forever, kwargs={"first_delay": 2}, daemon=True).start()
    uvicorn.run(app, host="127.0.0.1", port=8799, log_level="warning")
