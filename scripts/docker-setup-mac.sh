#!/usr/bin/env bash
# Install with Docker on a Mac in one go: Job Agent Chrome, build the image, create your user, start the container,
# check it can reach Chrome, and open the web app. Safe to run again: it keeps your data and user.
# The default install runs without Docker: scripts/setup-mac.sh. Use one or the other, not both at once.
#
# Usage: bash scripts/docker-setup-mac.sh [--skip-chrome] [--no-open]
#   --skip-chrome  don't (re)create or start Job Agent Chrome
#   --no-open      don't open the web app in your browser at the end
set -euo pipefail

SKIP_CHROME=0
OPEN=1
for arg in "$@"; do
  case "$arg" in
    --skip-chrome) SKIP_CHROME=1 ;;
    --no-open) OPEN=0 ;;
    -h|--help) sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown option: $arg (see --help)" >&2; exit 2 ;;
  esac
done

cd "$(dirname "$0")/.."
USER_ID="${JOBAGENT_USER:-default}"
URL="http://localhost:8765"

step() { printf '\n==> %s\n' "$1"; }

step "Checking Docker"
if ! command -v docker >/dev/null 2>&1; then
  echo "Docker isn't installed. Install Docker Desktop (https://www.docker.com/products/docker-desktop/) or" >&2
  echo "Rancher Desktop (https://rancherdesktop.io/), start it, and run this again." >&2
  exit 1
fi
if ! docker info >/dev/null 2>&1; then
  echo "Docker is installed but not running. Start Docker Desktop or Rancher Desktop, wait until it's ready," >&2
  echo "and run this again." >&2
  exit 1
fi
docker compose version >/dev/null 2>&1 || { echo "This needs Docker Compose v2 (docker compose)." >&2; exit 1; }
echo "Docker is running."

if [ "$SKIP_CHROME" = 0 ]; then
  step "Job Agent Chrome"
  bash scripts/install-chrome-launcher.sh --launch
fi

step "Your data folder"
# Create data/ here before Docker starts: a folder Docker creates for the mount belongs to root inside the container,
# and the app (which runs as its own user) can't write to it. An empty one Docker already made is replaced.
if [ -d data ] && [ -z "$(ls -A data)" ]; then rmdir data; fi
mkdir -p data
echo "Data is kept in $(pwd)/data"

step "Building the image (the first build downloads about 1 GB and takes a few minutes)"
docker compose build

if [ ! -f "data/users/$USER_ID/preferences.yaml" ]; then
  step "Creating your user ($USER_ID)"
  docker compose run --rm agent jobagent init
else
  step "Your user ($USER_ID) already exists: kept as it is"
fi

step "Starting the container"
docker compose up -d
status=""
for _ in $(seq 1 45); do
  status="$(docker inspect --format '{{.State.Health.Status}}' job-apply-agent 2>/dev/null || true)"
  [ "$status" = healthy ] && break
  sleep 2
done
if [ "$status" != healthy ]; then
  echo "The container isn't healthy yet ($status). See: docker compose logs agent" >&2
  exit 1
fi
echo "The web app is up."

step "Checking the container can reach Job Agent Chrome"
if ! docker compose exec -T agent jobagent browser check; then
  echo "Not reachable yet: open \"Job Agent Chrome\" from ~/Applications, then run:" >&2
  echo "  docker compose exec agent jobagent browser check" >&2
fi

step "Done"
echo "Open $URL, then:"
echo "  1. Settings → AI models: choose your models, then add an account: paste its API key, Test, Save."
echo "  2. Profile → Resume: add your resume and approve the profile."
echo "  3. Profile → Job targets: add the titles and places you want."
echo "  4. Settings: check the daily limits."
if [ "$OPEN" = 1 ] && command -v open >/dev/null 2>&1; then
  open "$URL"
fi
