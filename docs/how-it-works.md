# How Job Apply Agent works

The flow from search to sent application, the all-day agent loop, how Review stays stocked, how form questions
are answered, the per-step logs, and the safety rules. Setup and daily use are in the
[user manual](user-manual.md).

## The flow

```
search ─► match ─► prepare ─► Review (you approve) ─► send ─► report
             │         │
             │         └─ questions it can't answer safely ─► Questions tab (you answer once, it remembers)
             └─ undecided jobs ─► Matches tab
```

1. **Search** finds new Easy Apply jobs on LinkedIn (read-only), for each of your **job targets**: kinds of job
   such as "Backend developer" or "Data engineer", each with its own titles, locations and resume.
2. **Match:** your own rules filter first, then the Matcher model scores each job and decides apply, review or
   skip. A score of 70 or more is "apply"; 50–69 is "needs your call" on the Matches tab.
3. **Prepare** fills the form in Job Agent Chrome up to LinkedIn's review page, saves a review packet with a
   screenshot, and stops. Nothing is sent. Answers come from, in order: your saved answers, your profile, and the
   answer model, which must cite the profile facts it used (checked in code).
4. **Review:** you approve or decline each packet in the web UI.
5. **Send** submits an approved application only if the form still matches what you approved. Anything changed
   comes back to Review.
6. **Report:** a daily summary, with a notification.

**The agent works all day towards a goal**: send the daily cap
(`daily_application_cap`) while model spend stays under the daily budget (`max_cost_usd`). Between 09:00 and 21:00
the web UI service runs one turn at a time: it looks at where things stand, picks the next step by fixed rules,
runs one command and logs why.

![Agent loop: observe, decide, run one command, then the next turn](images/agent-loop.svg)

The next step is the first of these that applies:

1. run the safety check when something changed and approved applications are waiting;
2. send what's approved (by you, or, if you turn it on, automatically above a score such as 70 when nothing needs
   checking);
3. match newly found jobs (only as many as fit in the budget);
4. prepare the best waiting jobs for Review;
5. retry a failed application once (form problems only);
6. search a job target again when Review has room the waiting jobs can't fill, or to keep a stock of good jobs
   for later days (60 by default): at most every 180 minutes per target and 5 extra searches a day, a page deeper
   when the last search found nothing new, and 7 days back when it found mostly known jobs;
7. re-learn the Matcher after enough skips and declines;
8. tidy: give new answers a question type.

If a step changes nothing, that action is stalled for 30 minutes so the loop can't spin on it.

It stops only when the goal is met and the stock is full (or today's searches are used), the budget is spent (a $0.20 reserve is kept for sending), it's outside its
hours, or it needs you: approvals, questions, a LinkedIn sign-in or CAPTCHA, or Job Agent Chrome closed. The
**Agent** panel on Today shows what it's doing, what it waits for and today's decisions, with **Take next step
now**. Turn off **Work all day** under Settings → General; the 09:00 daily run and the Review refill below then work as before.

**Review keeps itself stocked**:

- **How many:** the daily cap (`daily_application_cap`) minus what's been sent today, minus what's already in
  Review.
- **When:** the agent loop prepares whenever Review has room. With the loop off, the web UI service checks every
  30 minutes between 08:00 and 21:00, and right after each run ends. It only starts when Job Agent Chrome is
  reachable and the agent is idle and not paused. No click is needed.
- **Which jobs:** "apply" matches first, then undecided jobs, best score first.
- **The score floor** for undecided jobs follows your own decisions: it starts at 60 and moves in 5-point bands,
  never below 50.
- **Closed postings** are spotted at the first step (about 9 seconds, no model calls), marked skipped, and replaced
  by the next job in line, so they don't use up a slot.

**How form questions get answered:** cheapest and safest first, and the first step with a checked answer wins.
Answers about one company or job stay with that job; everything else you answer is saved once and reused, however
the question is worded.

When nothing saved fits, the answer model gets the closest of your past answers, profile passages and job
description passages (searched with local embeddings, no API cost), and its draft is used only if code checks pass:

![RAG: the question is embedded and searched against past answers, profile and job; the model's draft must pass code checks](images/answer-rag.svg)

**Every application is logged step by step**: each step of the apply
flow writes one row of counts and ids (time, model cost, fields filled from your answers or by the model, where it
stopped), never question or answer text. The Applications page, the daily report and the eval bench's trajectory
suite read them.

![Step logs: each apply-graph step writes one row to app_steps, read by the application page, the daily report and the trajectory eval](images/step-logs.svg)

## Safety rules

- **You approve every submit that needs a look** (`run.mode = "prepare"` or `"review"`). An application whose job
  scored above `apply.auto_approve_above` (off, 0, in new installs) is approved without you only when nothing on it is flagged
  to check (no model-written text, no low-confidence answers); set it to 0 to approve everything yourself. `auto`
  mode exists but must be switched on in settings.
- **Hard limits:** a daily application cap, and a daily model budget (`[daily] max_cost_usd`). Pacing between
  browser actions. A stop file pauses everything.
- **Sensitive questions** (gender, ethnicity, disability, visa, salary and the like) never go to a model: only your
  own saved answers fill them.
- **Prompt injection:** text in a posting that's addressed to AI tools is removed before any model call, and the
  posting is flagged in red. A flagged job is never matched "apply" automatically, and its model answers always
  come to you.
- **The safety gate:** when the code, settings, models or active programs change, the safety suite reruns before
  the next run that could submit. While it fails, nothing is sent.
- **Your browser stays yours:** the agent never types your LinkedIn password; you sign in once in Job Agent Chrome.
