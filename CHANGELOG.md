# Changelog

All notable changes to this project are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.1.0] - not released yet

First public release.

### Added

- **Search** of LinkedIn Easy Apply jobs for several job targets, each with its own titles, places, workplace
  types and resume.
- **Matching:** your own rules first, then an AI model that scores each job from 0 to 100 and explains why; it
  learns from your approvals and skips.
- **Prepare and review:** forms are filled in Job Agent Chrome up to LinkedIn's review page, with a screenshot;
  you approve or decline in the web app, and only approved applications are sent.
- **Question answering** from saved answers, your profile and retrieval over past answers, with code checks;
  sensitive questions never go to a model.
- **The agent loop:** works all day towards the daily number of applications within the daily model budget, and
  stops only when it needs you.
- **Safety:** prepare mode, daily limits, a safety gate that reruns the safety suite after changes, prompt-
  injection filtering of job pages, and a Pause button.
- **Web app** (React) with Today, Review, Matches, Questions, Applications, Runs, Reports, Profile and Settings,
  light and dark themes, and a command menu.
- **Settings in the browser:** models and API keys with a Test button; no `.env` needed. Time zone taken from the
  browser.
- **Docker setup** in one container, with one-shot setup scripts for Windows and macOS.
- **Eval bench** with module, safety, retrieval and trajectory suites; per-step application logs; cost tracking
  per model call.
