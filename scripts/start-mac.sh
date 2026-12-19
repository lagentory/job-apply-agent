#!/usr/bin/env bash
# Start Job Apply Agent on a Mac (after scripts/setup-mac.sh): the agent and the web app at http://localhost:8765,
# opened in your browser. Keep this Terminal window open while it works; close it (or Ctrl+C) to stop.
#
# Usage: bash scripts/start-mac.sh [--no-open]
set -euo pipefail

OPEN=1
for arg in "$@"; do
  case "$arg" in
    --no-open) OPEN=0 ;;
    -h|--help) sed -n '2,5p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown option: $arg (see --help)" >&2; exit 2 ;;
  esac
done

cd "$(dirname "$0")/.."
URL="http://localhost:8765"
JOBAGENT=".venv/bin/jobagent"
[ -x "$JOBAGENT" ] || { echo "Not installed yet. Run first: bash scripts/setup-mac.sh" >&2; exit 1; }
if curl -fs -m 3 -o /dev/null http://127.0.0.1:8765/api/session; then
  echo "The agent is already running: $URL"
  if [ "$OPEN" = 1 ] && command -v open >/dev/null 2>&1; then open "$URL"; fi
  exit 0
fi

# Job Agent Chrome's debug port (scripts/install-chrome-launcher.sh) and the model cache inside data/.
export JOBAGENT_CDP_URL="${JOBAGENT_CDP_URL:-http://127.0.0.1:9222}"
export HF_HOME="${HF_HOME:-$(pwd)/data/cache/huggingface}"

if [ "$OPEN" = 1 ] && command -v open >/dev/null 2>&1; then
  # Open the browser once the web app answers (in the background, so the agent's log stays in this window).
  (for _ in $(seq 1 90); do
     if curl -fs -m 2 -o /dev/null http://127.0.0.1:8765/api/session; then open "$URL"; break; fi
     sleep 1
   done) &
fi
echo "Starting the agent: $URL  (keep this window open; close it or press Ctrl+C to stop)"
exec "$JOBAGENT" ui
