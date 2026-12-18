"""One container: the daily run starts from the web app (workflow/schedule.py), and settings.toml is read from
data/config/ (only ./data is mounted in Docker), else the template shipped with the code."""

from __future__ import annotations

from datetime import datetime, timedelta

from jobagent.config import load_app_settings
from jobagent.memory.repos import RunsRepo
from jobagent.workflow.schedule import DailySchedule


class FakeRunner:
    def __init__(self, ctx, errors=()):
        self.ctx, self.errors, self.started = ctx, list(errors), 0

    def start(self, kind):
        assert kind == "daily"
        if self.errors:
            raise ValueError(self.errors.pop(0))
        self.started += 1


class Clock:
    def __init__(self, at):
        self.at = at

    def now(self):
        return self.at

    def sleep(self, s):
        self.at += timedelta(seconds=s)


def test_daily_run_starts_waits_while_busy_and_skips_when_paused_or_done(make_user):
    ctx, conn = make_user("alice")
    when = datetime(2026, 12, 16, 9, 5)
    clock = Clock(when)
    logs = []
    sched = DailySchedule(FakeRunner(ctx), now=clock.now, sleep=clock.sleep, log=logs.append)
    assert sched.start_once(when) == "started" and sched.runner.started == 1

    busy = FakeRunner(ctx, ["Search is still running (started x).", "Match is still running (started y)."])
    sched = DailySchedule(busy, now=clock.now, sleep=clock.sleep, log=logs.append)
    assert sched.start_once(when) == "started" and busy.started == 1 and clock.at == when + timedelta(minutes=2)

    paused = FakeRunner(ctx, ["Paused: resume first."])
    assert DailySchedule(paused, now=clock.now, sleep=clock.sleep, log=logs.append).start_once(when) == "paused"

    always = FakeRunner(ctx, ["Search is still running."] * 500)
    clock.at = when
    out = DailySchedule(always, now=clock.now, sleep=clock.sleep, log=logs.append).start_once(when)
    assert out == "missed" and clock.at >= when + timedelta(minutes=ctx.app.daily.jitter_minutes + 60)

    RunsRepo(ctx, conn).start("daily")  # a daily run already started today (e.g. "Run daily now")
    done = FakeRunner(ctx)
    sched = DailySchedule(done, now=datetime.now, sleep=clock.sleep, log=logs.append)
    assert sched.start_once(datetime.now()) == "already" and done.started == 0


def test_settings_toml_in_data_config_wins_over_the_template(root, monkeypatch, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("JOBAGENT_DATA_DIR", str(data))
    base = load_app_settings(root).run.daily_application_cap
    (data / "settings.toml").write_text("[run]\ndaily_application_cap = 99\n", encoding="utf-8")  # not read
    (data / "config").mkdir()
    (data / "config" / "settings.toml").write_text("[run]\ndaily_application_cap = 27\n", encoding="utf-8")
    assert load_app_settings(root).run.daily_application_cap == 27 != base
