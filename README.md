# Job Apply Agent

[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue.svg)
![Runs locally](https://img.shields.io/badge/runs-locally-2496ED.svg)
![Windows | macOS](https://img.shields.io/badge/platform-Windows%20%7C%20macOS-lightgrey.svg)
[![Discord](https://img.shields.io/badge/chat-Discord-5865F2.svg?logo=discord&logoColor=white)](https://discord.gg/j5Ftmags7q)

**An open-source, human-in-the-loop LLM agent that runs your LinkedIn job search end to end.** It plans its own next
step, matches jobs to your resume, completes Easy Apply forms and learns from your decisions. Self-hosted, and works
with Claude, GPT, Gemini, DeepSeek, Grok, or local models through Ollama.

## 1. What Job Apply Agent does

Job hunting on LinkedIn is mostly repetition: run the same searches every day, open dozens of postings, decide
which ones fit, then fill in the same Easy Apply forms again and again. Job Apply Agent does that work for you,
all day, and leaves you only the decisions.

- **Searches** LinkedIn for each of your **job targets** (for example "Backend developer" in Vancouver, on-site or
  remote, and "Data engineer", remote anywhere in the United States), several times a day, and keeps a stock of good jobs for later
  days.
- **Matches** every job against your profile: your own rules filter first (excluded companies, keywords, salary,
  posting age), then an AI model scores the fit from 0 to 100 and explains why.
- **Prepares** applications in a Chrome window on your computer: it fills the Easy Apply form up to LinkedIn's
  final review page, takes a screenshot, and stops. Nothing is sent yet.
- **Answers form questions** from your profile and your earlier answers, and asks you only what it can't answer
  safely. You answer once; it remembers, however the question is worded next time.
- **Sends** what you approve in the **Review** tab (or, if you choose, high-scoring applications with nothing
  flagged), and checks the form still matches what you approved.
- **Reports** every day: jobs found, skipped, waiting for you, prepared, sent, and what it cost.

You work in a web app at **http://localhost:8765**: approve or decline prepared applications, answer the odd
question, and watch what the agent is doing and why. It uses LinkedIn **Easy Apply** jobs, and works with
Anthropic, OpenAI, Gemini, DeepSeek, OpenRouter, Groq, xAI, or a local model through Ollama.

## 2. Advantages

### 2.1 Security and privacy

- **No account to create, no server of ours.** There is no sign-up and no cloud service: the agent runs on your own
  computer.
- **Your data stays in `./data`.** Your profile, resumes, saved answers, job history, reports, settings and API
  keys are kept in the project's `data` folder on your disk, and are never committed to git.
- **Your LinkedIn password is never seen.** You sign in to LinkedIn yourself, once, in a separate Chrome window
  ("Job Agent Chrome"); the agent never types or stores your password.
- **Sensitive questions never go to an AI model.** Gender, ethnicity, disability, visa, salary and similar
  questions are filled only from answers you saved yourself.
- **Guarded against prompt injection.** Text in a posting that tries to instruct AI tools is removed before any
  model sees it, and the job is flagged for you.
- **You stay in control.** Daily limits on applications and model spend, a safety check that must pass before
  anything is sent, and a Pause button that stops everything.

The only data that leaves your computer is what the agent needs to work: LinkedIn pages in your Chrome, and the
job and profile text sent to the AI provider you choose, with your own API key.

### 2.2 Easy to use

- **One script installs it**, on Windows or Mac, and opens the web app.
- **Set up in the browser:** pick your AI model and paste a key (with a **Test** button), drop your resume to
  build your profile, add the jobs you want. No config files needed.
- **One place for decisions:** the **Review** tab shows each prepared application with its screenshot and
  answers; approve or decline with a click.
- **Modern web app** with light and dark themes, keyboard shortcuts and a command menu (Ctrl-K).

### 2.3 Efficiency: it works while you don't

- **An agent loop runs all day** (09:00–21:00 by default) towards one goal: send your daily number of
  applications within your daily budget. Each turn it looks at where things stand, picks the next useful step
  (search, match, prepare, send, retry), and logs why.
- **It only stops when it needs you:** applications to approve, a question to answer, or a LinkedIn sign-in.
- **It learns from you:** your approvals and skips retrain the job matcher, and every answer you give is reused.
- **It skips waste:** closed postings, jobs you already saw, and companies or keywords you excluded.

### 2.4 Return on investment

- **About 50 cents a day** in AI model costs. In our own use it's typically $0.25–$0.70 a day, and a hard daily
  budget ($1.00 by default) keeps it from ever running away.
- **At least 2 hours saved a day:** no daily searching, no reading every posting, no retyping the same answers.
  Your part is a few minutes in Review.
- **Free and open source** (Apache-2.0). You pay only your AI provider, directly.

## 3. Install and run

### What you need

- **Google Chrome.**
- **Node.js** 20.19 or later ([nodejs.org](https://nodejs.org), the LTS version), to build the web app.
- **A LinkedIn account.**
- **An API key** for an AI provider, such as Anthropic, OpenAI or Gemini (or a local model through Ollama, with
  no key).
- **Git**, to get the code (or download the repository as a ZIP).

Python isn't needed beforehand: the setup script installs [uv](https://docs.astral.sh/uv/), which brings the right
Python version. Windows 10/11 and macOS are supported; Linux isn't scripted yet.

### Windows

In PowerShell:

```powershell
git clone https://github.com/lagentory/job-apply-agent.git
cd job-apply-agent
powershell -ExecutionPolicy Bypass -File scripts\setup-windows.ps1
```

### macOS

In Terminal:

```bash
git clone https://github.com/lagentory/job-apply-agent.git
cd job-apply-agent
bash scripts/setup-mac.sh
```

### What the setup script does

1. Checks Node.js, and installs uv into your user folder if it's missing (no admin rights needed).
2. Installs the Python packages into the project's `.venv`. The first time downloads Python and about 300 MB and
   takes a few minutes.
3. Builds the web app.
4. Creates **Job Agent Chrome**, your installed Chrome with its own profile, and opens it. On Windows it adds
   shortcuts on the Desktop and in Startup; on a Mac, an app in `~/Applications` and a login item. It starts with
   your computer, so it's ready for the daily run.
5. Creates your user and the database in `./data`.
6. Checks the agent can reach Job Agent Chrome.
7. Starts the agent and opens the web app at **http://localhost:8765**.

It's safe to run again; your data is kept.

### Then

1. **Sign in to LinkedIn in the Job Agent Chrome window**, once, by hand. Keep that window open while the agent
   works.
2. **Open http://localhost:8765** and follow the four first-time setup steps in the
   [user manual](docs/user-manual.md#first-time-setup): models and API key, your profile, your job targets, your
   limits.

The agent then starts by itself.

### Everyday use

The agent runs in the window the setup script (or the start script) opened. Keep that window open while it works.

| To | Do |
|---|---|
| Stop the agent | Close its window, or press Ctrl+C in it |
| Start it again (after a restart, for example) | Windows: `powershell -ExecutionPolicy Bypass -File scripts\start-windows.ps1`<br>Mac: `bash scripts/start-mac.sh` |
| Update to the latest version | Stop the agent, `git pull`, then run the setup script again (your `data` folder is kept) |

No `.env` file is needed: models and keys are set in the web app, and your time zone is your computer's. If you
prefer files, `.env.example` lists everything `.env` can hold.

Prefer Docker? See [Running with Docker](docs/user-manual.md#running-with-docker-optional) in the user manual.

## 4. Configuration

### 4.1 User manual

The **[user manual](docs/user-manual.md)** covers everything you configure, all in the web app:

- **Models and API key** (Settings → AI models: + the provider, paste the key, Test).
- **Your profile from your resume** (Profile → Resume), and comparing it with your LinkedIn profile.
- **Job targets** (Profile → Job targets): titles, places, workplace types, and a resume for each target.
- **Limits and settings:** applications per day, daily model budget, auto-approve score, working hours.
- **Daily use:** what each tab is for, and the full settings and command reference.

When the agent waits for you (a LinkedIn sign-in, Chrome closed, the budget spent), the manual's
[When something needs you](docs/user-manual.md#when-something-needs-you) says what to do.

### 4.2 Video guide

**[▶ Watch on YouTube](https://youtu.be/dX19x3KzzwI)**: a video walkthrough of installing, first-time setup and a
day with the agent.

## How it works

**[docs/how-it-works.md](docs/how-it-works.md)** explains, with diagrams:
- the flow from search to sent application;
- the all-day agent loop and how it picks the next step;
- how Review stays stocked;
- how form questions are answered (saved answers, profile, and retrieval over your past answers);
- the per-step logs;
- the safety rules.

Built with [LangGraph](https://github.com/langchain-ai/langgraph) (orchestration and human-in-the-loop),
[DSPy](https://github.com/stanfordnlp/dspy) (every model task, with prompt optimization),
[Playwright](https://playwright.dev/) (the browser), [FastAPI](https://fastapi.tiangolo.com/) and React (the web
app), [ONNX Runtime](https://onnxruntime.ai/) (local embeddings) and SQLite.

## Responsible use

Job Apply Agent is built to help one person apply to jobs that really fit them, faster, not to flood employers.

- **Apply only where you'd apply by hand.** Keep your job targets and rules specific; the agent is no reason to
  send applications you wouldn't stand behind.
- **Keep the daily number modest** and review what the agent prepares. Recruiters read these applications.
- **Tell the truth.** The agent only uses facts from your own profile and answers; keep them accurate, and never
  ask it to claim experience you don't have.
- **One account, your own.** Don't run it for other people's LinkedIn accounts or as a service.
- **Respect LinkedIn.** Expect LinkedIn to notice automated use; see the disclaimer below.

## Community

**[Join us on Discord](https://discord.gg/j5Ftmags7q)** to ask questions, share how you use the agent, and hear about new
releases. Never post your API keys, LinkedIn session or personal details there.

## Contributing

Contributions are welcome: bug reports, fixes, new model providers, and documentation. See
**[CONTRIBUTING.md](CONTRIBUTING.md)** for the development setup (including a sandbox web app with made-up data,
no LinkedIn or API key needed), the checks to run, and the project's rules. Everyone taking part follows the
[Code of Conduct](CODE_OF_CONDUCT.md). Questions go to [Discord](https://discord.gg/j5Ftmags7q) or Discussions;
see [SUPPORT.md](SUPPORT.md). Changes are listed in [CHANGELOG.md](CHANGELOG.md).

## Security

Please **don't open a public issue for a security problem**: report it privately as described in
**[SECURITY.md](SECURITY.md)**. Never include your API keys, LinkedIn session or personal data in a report.

## Disclaimer

Job Apply Agent is an independent open-source project, **not affiliated with, endorsed by or supported by
LinkedIn**. Automating actions on LinkedIn may be against
[LinkedIn's User Agreement](https://www.linkedin.com/legal/user-agreement) and can lead to restrictions on your
account. You are responsible for how you use this software and for every application sent from your account. Keep
the daily limits low, review what the agent prepares, and use it at your own risk. The software is provided "as
is", without warranty of any kind (see the license).

## License

Licensed under the [Apache License, Version 2.0](LICENSE). See [NOTICE](NOTICE) for attribution, and
[THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md) for the licenses of the software it uses.
