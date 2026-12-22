# Job Apply Agent: user manual

How to configure the agent after it's installed and running (install: the project [README](../README.md#3-install-and-run)),
and how to use it day to day. Everything here is done in the web app at **http://localhost:8765** unless it says
otherwise.

## Contents

1. [First-time setup](#first-time-setup): models and API key, your profile, job targets, limits
2. [Daily use](#daily-use-web-ui): the tabs of the web app
3. [The Settings pages](#the-settings-pages), and the same [settings in a file](#key-settings-dataconfigsettingstoml)
4. [Commands](#commands): the command line
6. [When something needs you](#when-something-needs-you)
7. [Running with Docker](#running-with-docker-optional) (optional)
8. [Uninstall](#uninstall)

## First-time setup

Do these four steps once, in order. **Profile** and **Settings** are at the bottom of the sidebar, below the status
line. While something still stops the agent, they turn amber with a count; point at one to see what's missing, with
a link to fix it. Until step 1 is done, the agent shows "Set your models" and runs nothing that needs a model.

### 1. Models and API key (Settings → AI models)

1. **Main model** (matching, answers, tailoring) and **Fast model** (classifying questions), each written as
   `provider/model`, for example `anthropic/claude-opus-5-5` and `anthropic/claude-haiku-5-5`. Other providers
   work too (OpenAI, Gemini, DeepSeek, OpenRouter, Groq, xAI, or local Ollama with no key). The **Teacher model** and
   **Optimizer budget** are only for prompt optimization; you can leave them for later.
2. Under **Accounts**, click **+ the provider** (for example **+ Anthropic**), paste its **API key** and click **Test**: one
   tiny call checks the model and key. Then **Save**. Accounts you have show which models use them, with **Test** and
   **Replace**; keys added here also have **Remove** (a key from `.env` is removed in that file).
3. Keys are stored in `data\users\default\settings.env` and never shown in full again (only the last 4 characters).

### 2. Your profile, from your resume (Profile → Resume)

1. **Drop your resume** (.pdf, .docx or .txt) on the page, then click **Use as my profile**. Importing takes a
   minute or two; progress shows on Today.
2. **Check it under My resume** (the first of the page's two views): contact, summary, jobs, education, skills, certifications. Every answer and
   tailored resume is built from these facts. Fix anything with **Edit** or **Add** on its section; edits are saved
   as corrections, so they survive importing the file again.
3. Click **Review & approve**. Click **Render now** to get the resume the agent sends (PDF and DOCX); the preview
   beside your resume says when it's out of date, and **Layout** sets its font, size and margins.
4. Optional: the second view, **Compare with LinkedIn**, reads your LinkedIn profile and lists what differs, the items needing a
   decision first. Copy items either way, one at a time or all at once.

Command-line alternative ([Commands](#commands)): `jobagent profile import-resume <file>`, then
`jobagent profile approve`.

### 3. What to search for (Profile → Job targets)

1. Each target is complete on its own: its **titles**, its **places** (each with its own workplace types, for
   example "Vancouver, BC" with on-site, hybrid and remote, and "Canada" with remote only), how recent a posting must
   be, its LinkedIn options (Easy Apply only, experience levels), words and a minimum salary to skip, and the resume
   sent with these jobs. **Add a LinkedIn target** starts from your first target's places and options;
   **Duplicate** copies one. There are no shared defaults: changing one target never changes another.
2. **Never apply to** is one list of companies for every target: click **Edit list**.
3. Switch off **Search this target** to pause one without deleting it. Later, **More titles to search** suggests titles your good
   matches use, one click each.

### 4. Limits, then let it work (Settings)

Check these before the first day. New installs start with:

| Setting | Where | Default | Meaning |
|---|---|---|---|
| Applications sent per day | Agent → Applying | 5 | the daily goal and cap; raise it once you trust what the agent prepares |
| Model spend per day | AI models → Spending | $1.00 | all model calls together; the agent stops spending at this |
| Approve without me when the score is above | Agent → Applying | 0 (off) | prepared applications scoring above this, with nothing flagged to check, are sent without you; **0 = you approve every one**. 70 is a common choice once you trust the matching |
| Working hours | General → Schedule | 09:00–21:00 | when the agent loop works |
| Daily run starts at | General → Schedule | 09:00 | the scheduled search, match and prepare; **Weekdays only** is on |

That's all: the **agent loop starts by itself**. It searches your targets, matches jobs against your profile,
prepares applications up to LinkedIn's review page and puts them in **Review**, asks on **Questions** when a form
asks something your profile and earlier answers don't cover, and sends what you (or the score rule) approved.
**Today** shows what it's doing; **Pause** stops everything.

### Good to know

- Settings you change on the page are saved in `data\users\default\settings.toml`. To edit the app-wide defaults
  by hand instead: `mkdir data\config`, copy `src\jobagent\defaults\settings.example.toml` to
  `data\config\settings.toml`, edit it, then restart the agent (close its window and run the start script; with
  Docker: `docker compose restart`).
- The default install (`scripts/setup-windows.ps1` or `scripts/setup-mac.sh`) puts everything in the project
  folder (`.venv`, `data`) and starts the agent; `scripts/start-windows.ps1` or `scripts/start-mac.sh` start it
  again later.
- Updating: stop the agent, `git pull`, then run the setup script again. Your `data\` folder is kept.
- Run the agent one way only, from its start script or from Docker, never both at once: they share `data`.

## Daily use (web UI)

Open http://localhost:8765. Pick a theme (Light, Dark, or a named one such as Rosé Pine, Catppuccin, One Dark,
Dracula, Night Owl or Tokyo Night) and how much motion you want at the top of **Settings → General**; both are saved
in that browser only. Ctrl-K opens the command menu. On Matches, `J`/`K` move between jobs, `A` applies, `S` skips
and `U` undoes.

| Tab | What you do there |
|---|---|
| **Today** | What happened today and what's waiting for you; pause or resume the agent |
| **Review** | Approve or decline prepared applications, then send the approved ones |
| **Matches** | Jobs that need your call. Sort by best score, or by newest posting then score; prepare the best ones now |
| **Questions** | Answer what the agent couldn't answer safely; it suggests answers from your history. Every waiting job shows its Matcher score; view by question or by job, and send one job back to Matches or drop it without affecting the others |
| **Applications** | Each application, with its per-step timeline (time, cost, fields, where it stopped) |
| **Runs** | Background runs and their logs |
| **Reports** | Per-day numbers (found, skipped, needs your call, prepared, approved, submitted, cost) and by job target; daily reports, the eval bench and the safety gate's state |
| **Profile** | **Job targets**: one card per target with its titles, places, LinkedIn options, skip rules and resume, plus the companies to never apply to. **Resume**: your resume, editable section by section, beside its rendered PDF; **Compare with LinkedIn** lists the differences, the ones needing a decision first, with copy-all actions. **Answers**: all your saved answers to application questions, to edit or delete, with filters by topic, reuse and answer type. Answers about one company or job show dimmed and are used for that job only; **Reuse for other jobs** changes that |
| **Settings** | Everything you can configure, on five pages: see [The Settings pages](#the-settings-pages) |

## The Settings pages

| Page | What's on it |
|---|---|
| **General** | Theme and motion; **Schedule** (time zone, working hours, work all day, when the daily run starts, weekdays only, random delay); **Notifications** (channels, when to notify, and the ntfy or Telegram details) |
| **AI models** | **Models**; **Accounts** (your API keys); **Spending** (model spend per day, budget kept for sending, weekly bench budget) |
| **Agent** | **Applying** (mode, applications per day, approving without you, retries); **Review** (its size, the Matcher's "apply" score); **Answers** (how sure the agent must be to answer by itself); **Searching** (how often and how deep); **Tailoring** (tailored resumes and cover letters) |
| **Browser** | **Job Agent Chrome**: whether it's reachable, and buttons to open LinkedIn pages in it; **Pacing** (pauses between actions, timeouts) |
| **Advanced** | Fine-tuning you can leave alone: keeping a backlog of good jobs, and the daily run's internals |

- **Changing an option:** switches, lists and numbers save as you change them and show **✓ Saved**. A dot marks
  anything you changed; **Reset to …** puts its default back.
- **Finding one:** **Search settings** looks through every page; **Changed** lists only what you changed.
- **Setup checklist:** shows at the top while something still stops the agent, and disappears when all is done.
- The resume's font, size and margins are on **Profile → Resume**, under **Layout**.

## Key settings (`data/config/settings.toml`)

The same settings by their names in the file, for editing by hand. A value changed on the Settings pages wins over
the file.

| Setting | What it does |
|---|---|
| `[run] mode` | `dry_run`, `prepare` (fill to the review page, you approve), `review` or `auto` |
| `[run] daily_application_cap` | Most applications sent per day |
| `[matching] apply_threshold` | Score at which the Matcher says "apply" (70) |
| `[daily] at`, `prepare_limit`, `max_cost_usd` | Daily run time, most jobs prepared per run, daily model budget |
| `[daily] review_target`, `review_floor_min` | Cap on Review's size (0 means the daily cap), lowest score floor |
| `[apply] auto_approve_above` | Approve without you above this score when nothing is flagged (0 = off) |
| `[daily] auto_prepare_minutes`, `auto_prepare_hours` | How often Review refills itself (0 turns it off), and when |
| `[agent] enabled`, `hours` | The all-day agent loop, and when it may use LinkedIn (09:00–21:00) |
| `[agent] search_cooldown_minutes`, `max_searches_per_day`, `max_search_pages` | Extra searches: 180 min per target, 5 a day, up to 4 pages |
| `[agent] budget_reserve_usd`, `retry_failed` | Budget kept for sending ($0.20); one retry for failed forms |
| `[daily] bench_weekday` | Weekly eval bench run (off by default) |
| `[apply] step_log_days` | How long per-step logs are kept (180 days) |

Models, provider and API keys are set on **Settings → AI models** (or in `.env`). Your own LinkedIn and
resume profile stays in `data/users/<id>/`, which is never committed.

## Commands

Run them in the project folder, as `jobagent ...` with the folder's own copy:

- Windows: `.venv\Scripts\jobagent.exe ...` (for `browser` commands, first `$env:JOBAGENT_CDP_URL = 'http://127.0.0.1:9222'`)
- Mac: `.venv/bin/jobagent ...` (for `browser` commands, first `export JOBAGENT_CDP_URL=http://127.0.0.1:9222`)
- Docker: `docker compose exec -T agent jobagent ...`

`--user ID` picks a user (default `default`). Commands that change data can run while the agent runs, but never
write `data\app.db` with other tools while it runs.

| Area | Commands |
|---|---|
| Setup | `init`, `config check`, `user list` / `export` / `delete --yes` |
| Profile | `profile import-resume FILE`, `profile sync` (your LinkedIn profile, read-only), `profile apply-extras`, `profile show`, `profile approve`, `resume render` |
| Browser | `browser login`, `browser check` |
| Jobs | `search [--target NAME]`, `jobs list`, `jobs show ID`, `match`, `review matches`, `label jobs` |
| Apply | `apply --mode dry_run\|prepare\|review [--limit N] [--job ID]`, `review applications`, `review show ID`, `review approve ID`, `review decline ID`, `submit-approved` |
| Questions and answers | `questions pending`, `questions suggest`, `ask "QUESTION"`, `answers draft` / `import FILE` / `list` / `delete ID` |
| Tailoring (optional) | `tailor JOB_ID [--cover-letter]`, `tailored show ID`, `tailored rate ID better\|same\|worse` |
| Daily run | `daily`, `worker`, `schedule status`, `report [--date D]`, `notify test`, `ui` |
| Models and learning | `modules`, `run MODULE -i key=value`, `examples import\|list\|seed`, `optimize MODULE`, `eval MODULE [--model ...]`, `learn`, `programs list` / `activate ID`, `prompts show MODULE` |
| Eval bench | `bench export`, `bench run [--suite all\|modules\|safety\|retrieval\|trajectory]`, `bench gate [--force]` |
| Cost | `usage [--by module\|command\|run_id\|phase\|model\|day] [--since 7d] [--runs]` |

Every model call is logged with tokens and cost, never prompt text. Optional Grafana Cloud export: install the
`otel` extra, set `JOBAGENT_OTEL=on` and `OTEL_*` in `.env`, and import
`observability/grafana/jobagent-cost-tokens.json`.


## When something needs you

The agent works on its own until it needs you. The **Agent** panel on **Today** says what it waits for:

| The panel says | What it means | What you do |
|---|---|---|
| **Waiting for you** | Applications wait in **Review**, or a form question waits in **Questions** | Approve or decline in Review; answer in Questions. The agent goes on at once. |
| **LinkedIn needs you** | LinkedIn signed you out, or asks for a code or a CAPTCHA | Do it yourself in the Job Agent Chrome window. The agent never types your password or solves a CAPTCHA. It also tries again by itself after 30 minutes (then 1, 2, up to 4 hours), so it picks up once you've fixed it. |
| **LinkedIn pause** | LinkedIn asked to slow down ("Too Many Requests", "unusual activity") | Nothing. Browser work waits 30 minutes (doubling each time it happens again that day, up to 4 hours) and then resumes by itself; matching and other work without the browser carry on. |
| **Chrome not reachable** | The Job Agent Chrome window is closed | Open **Job Agent Chrome** (Windows: the Desktop shortcut; Mac: `~/Applications`). |
| **Set your models** | No AI model chosen yet | Settings → AI models (first-time setup, step 1). |
| **Budget spent** | Today's model spend reached your daily budget | Nothing; it carries on tomorrow. Or raise **Model spend per day** in Settings → AI models. |
| **Goal met** | Today's number of applications is sent | Nothing; it keeps a stock of good jobs for the next days. |
| **Outside hours** | Outside the agent's working hours (09:00–21:00 by default) | Nothing, or change **Working hours** in Settings → General. |
| **Paused** | You paused it | Click **Resume**. |

Nothing happened today? Your computer was off or asleep, or the agent wasn't running. Start it again (the start
script, or `docker compose up -d` with Docker); it picks up where it stopped, or use **Run daily now** on Today.

**What the agent never does:** type your LinkedIn password or solve a CAPTCHA; make up experience or answers (it
asks you); send more than your daily limit or spend more than your budget; send an application that needs a look
without your approval; put the web app or its control of Job Agent Chrome on the internet (both are reachable
only from your own computer); or touch your everyday Chrome.

## Running with Docker (optional)

Instead of the default install, the agent can run in a Docker container. Everything it does is the same; the
container holds Python and the packages, and your data stays in the project's `data` folder.

**What you need:** [Rancher Desktop](https://rancherdesktop.io/) (tested) or
[Docker Desktop](https://www.docker.com/products/docker-desktop/), installed and running, plus Google Chrome. Node.js
isn't needed. On Linux the container can't reach Chrome's debug port on the host without a different Docker network
setup, so it isn't supported yet.

**Install in one go,** in the project folder:

- Windows (PowerShell): `powershell -ExecutionPolicy Bypass -File scripts\docker-setup-windows.ps1`
- Mac (Terminal): `bash scripts/docker-setup-mac.sh`

The script checks Docker is running, sets up Job Agent Chrome, creates `data`, builds the image, creates your
user, starts the container `job-apply-agent` and waits until it's healthy, checks it can reach Job Agent Chrome,
and opens http://localhost:8765. It's safe to run again.

<details>
<summary>Step by step, without the script</summary>

```powershell
# 1. Job Agent Chrome (Windows; on a Mac: bash scripts/install-chrome-launcher.sh --launch)
powershell -ExecutionPolicy Bypass -File scripts\install-chrome-launcher.ps1 -Launch
# 2. Create the data folder first (if Docker creates it, the app can't write to it), then build, create your
#    user, start, check Chrome
mkdir data
docker compose build
docker compose run --rm agent jobagent init
docker compose up -d
docker compose exec agent jobagent browser check
```

</details>

| To | Run in the project folder |
|---|---|
| Stop the agent | `docker compose stop` |
| Start it again | `docker compose up -d` (it also starts by itself with Docker) |
| See its log | `docker compose logs -f agent` |
| Run a command | `docker compose exec -T agent jobagent ...` ([Commands](#commands)) |
| Update to the latest version | `git pull`, then `docker compose build`, then `docker compose up -d` (your `data` folder is kept) |

Switching between the default install and Docker is fine, as both use the same `data` folder; just stop one before
starting the other.

## Uninstall

1. Stop the agent: close its window (with Docker: `docker compose down` in the project folder).
2. Remove Job Agent Chrome and its LinkedIn session:
   - Windows: `powershell -ExecutionPolicy Bypass -File scripts\install-chrome-launcher.ps1 -Uninstall -RemoveProfile`
   - Mac: `bash scripts/install-chrome-launcher.sh --uninstall --remove-profile`
3. Delete the project folder. Your data (profile, answers, history, keys) is in its `data` folder, so this removes
   it too.
