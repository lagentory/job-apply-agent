# Security policy

## Reporting a vulnerability

**Please don't open a public issue for a security problem.** Report it privately with GitHub's
**[Report a vulnerability](../../security/advisories/new)** form (repository → Security → Advisories). Include:

- what the problem is and what an attacker could do with it;
- the steps to reproduce it (a made-up job page or form is ideal);
- the version or commit you tested.

Never include your API keys, LinkedIn session, `data/` folder or personal details in a report.

We aim to acknowledge a report within 7 days and to agree on a fix and a disclosure date with you. Credit is given
in the release notes unless you prefer otherwise.

## Supported versions

Only the latest release (and `main`) receives security fixes.

## In scope

Job Apply Agent runs on the user's own computer and drives their own Chrome, so the most important risks are:

- **Prompt injection from job pages and forms:** text in a posting or a form that makes the agent do something
  the user didn't approve (send, answer a sensitive question, leak profile data, change settings).
- **Sending without approval:** any way an application is submitted outside the rules (prepare and review modes,
  the auto-approve score, the safety gate, the daily limits).
- **Credential handling:** API keys or the LinkedIn session leaking into logs, reports, the web app, exports or
  model prompts.
- **The local web app and Chrome debug port:** anything that makes them reachable from another machine, or lets a
  web page in the user's browser act on the web app (CSRF, origin checks).
- **The Docker setup:** anything that exposes the container or the `data/` folder beyond the user's computer.

## Out of scope

- LinkedIn restricting an account because of automated use; that risk is described in the README's disclaimer.
- Problems that need an attacker who already controls the user's computer or Docker.
- The security of the AI provider a user chooses.
