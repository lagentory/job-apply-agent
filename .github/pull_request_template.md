## What and why

<!-- What does this change, and why? Link the issue: "Fixes #123". -->

## How it was tested

<!-- Tests added or changed; what you tried by hand (the sandbox: python scripts/ui_sandbox.py). -->

## Checklist

- [ ] `ruff check` and `ruff format --check` pass (`src tests scripts`)
- [ ] `pytest` passes
- [ ] Web app: `npx tsc --noEmit -p .`, `npx vitest run` and `npm run build` pass (if `web-ui/` changed)
- [ ] Docs updated (README, `docs/user-manual.md` or `docs/how-it-works.md`) if behaviour or settings changed
- [ ] No personal data: nothing from `data/` or `.env`, no real names, emails, resumes, job ids or screenshots
- [ ] Keeps the human in the loop: nothing is sent, typed into a password field or answered for a sensitive
      question without the user
