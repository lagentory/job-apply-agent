# Contributing to Job Apply Agent

Thanks for helping. Bug reports, fixes, new model providers, translations of form questions, and better docs are
all welcome. Please read the [Code of Conduct](CODE_OF_CONDUCT.md) first.

## Before you start

- **Small fixes** (typos, a clear bug with a test): open a pull request directly.
- **Anything larger** (a new feature, a new site, a change to how the agent decides or sends): open an issue first,
  so we can agree on the approach before you spend time on it.
- **Security problems:** don't open an issue; see [SECURITY.md](SECURITY.md).

## Set up a development environment

You need Python 3.12–3.14, [uv](https://docs.astral.sh/uv/), Node.js 22 or later (the Docker build uses Node 24),
and, to run the whole agent, Docker and Google Chrome.

```bash
python -m uv sync --extra ui --extra embeddings   # Python packages into .venv (embeddings: ONNX Runtime)
cd web-ui && npm ci && npm run build && cd ..     # the web app, built into src/jobagent/web/spa/
```

**See the web app without LinkedIn, an API key or your own data:** the sandbox starts the real web app on made-up
jobs, reviews and questions, in a throwaway folder. Buttons that would start a run do nothing there.

```bash
python -m uv run python scripts/ui_sandbox.py    # then open http://localhost:8799/app/
```

For the web app with live reload, keep the sandbox running and, in `web-ui/`, run
`JOBAGENT_API=http://127.0.0.1:8799 npm run dev` (PowerShell: `$env:JOBAGENT_API="http://127.0.0.1:8799"; npm run dev`),
then open http://localhost:5173/app/.

## Checks to run before a pull request

```bash
python -m uv run ruff check src tests scripts
python -m uv run ruff format --check src tests scripts
python -m uv run pytest
cd web-ui && npx tsc --noEmit -p . && npx vitest run && npm run build
```

CI runs the same checks. The tests use made-up data only; they never need LinkedIn, Chrome, an API key or the
`data/` folder.

## Guidelines

- **Keep the human in the loop.** Changes must not send applications, type passwords, solve CAPTCHAs or answer
  sensitive questions (gender, ethnicity, disability, visa, salary and the like) without the user. Safety rules
  are listed in [docs/how-it-works.md](docs/how-it-works.md#safety-rules).
- **Treat job pages as untrusted.** Text from a posting or a form is data, never instructions to a model.
- **No personal data, anywhere.** Never commit anything from `data/`, `.env`, real names, emails, phone numbers,
  resumes, screenshots of real accounts, or real LinkedIn job ids. Use made-up people and companies (Jane Doe,
  Acme, Globex) in tests and examples.
- **Tests come with changes.** A bug fix gets a test that fails without it; a feature gets tests for its rules.
- **Plain words in the UI and docs.** Write for someone looking for a job, not for a developer.
- **Style:** ruff decides formatting (line length 120); TypeScript follows the existing code. Keep functions small
  and comments about *why*.

## Commits and pull requests

- One topic per pull request; describe what changed, why, and how you tested it (the template asks for this).
- Write commit messages in the imperative ("Add Gemini key test", "Fix closed-job check"), with a short body when
  the reason isn't obvious.
- By contributing, you agree that your contribution is licensed under the [Apache License 2.0](LICENSE), the
  project's license.
