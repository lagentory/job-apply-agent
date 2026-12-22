#!/usr/bin/env bash
# Install and start Job Apply Agent on a Mac, without Docker: Python packages (uv fetches Python itself), the web
# app, Job Agent Chrome, your user, a Chrome check, then the agent and the web app at http://localhost:8765.
# Safe to run again: it keeps your data and user. Needs Google Chrome and Node.js 20.19 or later.
# To start the agent again later: bash scripts/start-mac.sh. To install with Docker instead:
# bash scripts/docker-setup-mac.sh (use one or the other, not both at once).
#
# Usage: bash scripts/setup-mac.sh [--skip-chrome] [--no-start]
#   --skip-chrome  don't (re)create or start Job Agent Chrome
#   --no-start     install only; don't start the agent at the end
set -euo pipefail

SKIP_CHROME=0
START=1
for arg in "$@"; do
  case "$arg" in
    --skip-chrome) SKIP_CHROME=1 ;;
    --no-start) START=0 ;;
    -h|--help) sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown option: $arg (see --help)" >&2; exit 2 ;;
  esac
done

cd "$(dirname "$0")/.."
USER_ID="${JOBAGENT_USER:-default}"
UV_VERSION="0.13.13"

step() { printf '\n==> %s\n' "$1"; }
fail() { echo "$1" >&2; exit 1; }

step "Checking what this needs"
# Something already answering on 8765 (the agent from an earlier run, or the Docker container) shares data/:
# two copies must never run at once.
if curl -fs -m 3 -o /dev/null http://127.0.0.1:8765/api/session; then
  fail "The agent is already running on http://localhost:8765 (an earlier start, or the Docker container). Stop it first: close its Terminal window, or run: docker compose stop"
fi
node_ok=0
if command -v node >/dev/null 2>&1; then
  IFS=. read -r major minor _ <<<"$(node --version | sed 's/^v//')"
  if [ "$major" -gt 20 ] || { [ "$major" -eq 20 ] && [ "$minor" -ge 19 ]; }; then node_ok=1; fi
fi
[ "$node_ok" = 1 ] || fail "Node.js 20.19 or later is needed to build the web app. Install the LTS version from https://nodejs.org (or run: brew install node), then run this again."
echo "Node.js $(node --version) found."

if command -v uv >/dev/null 2>&1; then UV="$(command -v uv)"
elif [ -x "$HOME/.local/bin/uv" ]; then UV="$HOME/.local/bin/uv"
else
  step "Installing uv $UV_VERSION (Python's package manager, into your home folder; no admin rights)"
  curl -LsSf "https://astral.sh/uv/$UV_VERSION/install.sh" | sh
  UV="$HOME/.local/bin/uv"
  [ -x "$UV" ] || fail "Could not install uv (see above). See https://docs.astral.sh/uv/ to install it by hand."
fi
echo "uv found: $UV"

step "Installing the Python packages (the first time downloads Python and about 300 MB; a few minutes)"
"$UV" sync --frozen --extra ui --extra otel --extra embeddings

step "Building the web app"
(cd web-ui && npm ci --no-audit --no-fund && npm run build)

if [ "$SKIP_CHROME" = 0 ]; then
  step "Job Agent Chrome"
  bash scripts/install-chrome-launcher.sh --launch
fi

step "Your data folder"
mkdir -p data
echo "Data is kept in $(pwd)/data"

JOBAGENT=".venv/bin/jobagent"
export JOBAGENT_CDP_URL="${JOBAGENT_CDP_URL:-http://127.0.0.1:9222}"
export HF_HOME="${HF_HOME:-$(pwd)/data/cache/huggingface}"
if [ ! -f "data/users/$USER_ID/preferences.yaml" ]; then
  step "Creating your user ($USER_ID)"
  "$JOBAGENT" init
else
  step "Your user ($USER_ID) already exists: kept as it is"
fi

step "Checking the agent can reach Job Agent Chrome"
if ! "$JOBAGENT" browser check; then
  echo "Not reachable yet: open \"Job Agent Chrome\" from ~/Applications. The agent waits for it." >&2
fi

step "Installed"
echo "Next, in the web app (http://localhost:8765):"
echo "  1. Settings → AI models: choose your models, then add an account: paste its API key, Test, Save."
echo "  2. Profile → Resume: add your resume and approve the profile."
echo "  3. Profile → Job targets: add the titles and places you want."
echo "  4. Settings: check the daily limits."
echo "To start the agent again later (after closing it or restarting your Mac):"
echo "  bash scripts/start-mac.sh"
if [ "$START" = 1 ]; then
  exec bash scripts/start-mac.sh
fi
