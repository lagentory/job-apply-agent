#!/usr/bin/env bash
# Creates "Job Agent Chrome" on a Mac: your installed Chrome with its own profile and a debug port on this Mac only,
# which the Job Agent container drives (the macOS twin of install-chrome-launcher.ps1; docs/workflow/04-user-guide-docker.md).
#
# - Finds Google Chrome (no download, nothing else installed).
# - Uses a separate profile in ~/Library/Application Support/JobAgent/chrome-profile: your everyday Chrome, its tabs
#   and sign-ins are untouched. You sign in to LinkedIn there once, by hand.
# - Adds a "Job Agent Chrome" app to ~/Applications (open it from Spotlight, Launchpad or the Dock) and starts it
#   when you log in (a LaunchAgent), so it is open when the daily run starts.
# - Chrome listens on 127.0.0.1 only. Docker Desktop and Rancher Desktop reach it through host.docker.internal.
#   Anything else running on this Mac can reach that port too, so only use this profile for Job Agent and quit it
#   when you don't want it driven.
#
# Usage:
#   bash scripts/install-chrome-launcher.sh [--launch] [--port 9222] [--no-startup]
#   bash scripts/install-chrome-launcher.sh --uninstall [--remove-profile]
#
#   --launch          start it now and check the port answers
#   --port N          debug port (default 9222; set JOBAGENT_CDP_URL in .env if you change it)
#   --no-startup      don't start it when you log in
#   --uninstall       remove the app and the login item (the profile stays unless --remove-profile)
#   --remove-profile  with --uninstall: also delete the profile (signs you out of LinkedIn there)
set -euo pipefail

NAME="Job Agent Chrome"
LABEL="com.jobagent.chrome"
PORT=9222
STARTUP=1
LAUNCH=0
UNINSTALL=0
REMOVE_PROFILE=0

while [ $# -gt 0 ]; do
  case "$1" in
    --port) PORT="${2:?--port needs a number}"; shift 2 ;;
    --port=*) PORT="${1#*=}"; shift ;;
    --no-startup) STARTUP=0; shift ;;
    --launch) LAUNCH=1; shift ;;
    --uninstall) UNINSTALL=1; shift ;;
    --remove-profile) REMOVE_PROFILE=1; shift ;;
    -h|--help) sed -n '2,24p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown option: $1 (see --help)" >&2; exit 2 ;;
  esac
done
case "$PORT" in ''|*[!0-9]*) echo "--port must be a number, not '$PORT'" >&2; exit 2 ;; esac

PROFILE_DIR="$HOME/Library/Application Support/JobAgent/chrome-profile"
APP="$HOME/Applications/$NAME.app"
AGENT="$HOME/Library/LaunchAgents/$LABEL.plist"

unload_agent() {
  if command -v launchctl >/dev/null 2>&1 && [ -f "$AGENT" ]; then
    launchctl bootout "gui/$(id -u)" "$AGENT" >/dev/null 2>&1 || launchctl unload "$AGENT" >/dev/null 2>&1 || true
  fi
}

if [ "$UNINSTALL" = 1 ]; then
  unload_agent
  [ -f "$AGENT" ] && rm -f "$AGENT" && echo "Removed the login item $AGENT"
  [ -d "$APP" ] && rm -rf "$APP" && echo "Removed $APP"
  if [ "$REMOVE_PROFILE" = 1 ] && [ -d "$PROFILE_DIR" ]; then
    rm -rf "$PROFILE_DIR"
    echo "Removed the profile $PROFILE_DIR"
  else
    echo "Kept the profile $PROFILE_DIR (add --remove-profile to delete it)."
  fi
  exit 0
fi

find_chrome() {
  local c
  for c in "${JOBAGENT_CHROME_BIN:-}" \
           "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
           "$HOME/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"; do
    if [ -n "$c" ] && [ -x "$c" ]; then echo "$c"; return 0; fi
  done
  if command -v mdfind >/dev/null 2>&1; then
    c="$(mdfind "kMDItemCFBundleIdentifier == 'com.google.Chrome'" 2>/dev/null | head -n 1)"
    if [ -n "$c" ] && [ -x "$c/Contents/MacOS/Google Chrome" ]; then echo "$c/Contents/MacOS/Google Chrome"; return 0; fi
  fi
  return 1
}

if ! CHROME="$(find_chrome)"; then
  echo "Google Chrome was not found. Install it from https://www.google.com/chrome/ and run this again." >&2
  exit 1
fi
mkdir -p "$PROFILE_DIR" "$HOME/Applications" "$HOME/Library/LaunchAgents"

# The app: a tiny bundle whose program starts Chrome with the Job Agent profile and port. Starting the Chrome
# binary directly (not `open -a`) gives a separate Chrome next to your everyday one.
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS"
cat > "$APP/Contents/MacOS/job-agent-chrome" <<EOF
#!/bin/bash
exec "$CHROME" --remote-debugging-port=$PORT --remote-debugging-address=127.0.0.1 \\
  --user-data-dir="$PROFILE_DIR" --no-first-run --no-default-browser-check https://www.linkedin.com/feed/
EOF
chmod +x "$APP/Contents/MacOS/job-agent-chrome"
cat > "$APP/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>$NAME</string>
  <key>CFBundleDisplayName</key><string>$NAME</string>
  <key>CFBundleIdentifier</key><string>$LABEL</string>
  <key>CFBundleExecutable</key><string>job-agent-chrome</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSUIElement</key><true/>
</dict>
</plist>
EOF
echo "Created $APP"

unload_agent
if [ "$STARTUP" = 1 ]; then
  cat > "$AGENT" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>$APP/Contents/MacOS/job-agent-chrome</string></array>
  <key>RunAtLoad</key><true/>
</dict>
</plist>
EOF
  echo "Created the login item $AGENT (starts it when you log in)"
else
  rm -f "$AGENT"
fi

echo "Chrome:  $CHROME"
echo "Profile: $PROFILE_DIR"
echo "Port:    127.0.0.1:$PORT"

if [ "$LAUNCH" = 1 ]; then
  if curl -fsS --max-time 2 "http://127.0.0.1:$PORT/json/version" >/dev/null 2>&1; then
    echo "Job Agent Chrome is already running."
  else
    nohup "$APP/Contents/MacOS/job-agent-chrome" >/dev/null 2>&1 &
    ok=0
    for _ in $(seq 1 20); do
      sleep 0.5
      if v="$(curl -fsS --max-time 2 "http://127.0.0.1:$PORT/json/version" 2>/dev/null)"; then
        echo "Job Agent Chrome is up: $(printf '%s' "$v" | sed -n 's/.*"Browser": *"\([^"]*\)".*/\1/p')"
        ok=1
        break
      fi
    done
    if [ "$ok" = 0 ]; then
      echo "No answer on port $PORT. If a Job Agent Chrome window was already open without the port, quit it" >&2
      echo "(Cmd+Q) and open \"$NAME\" from ~/Applications." >&2
    fi
  fi
fi
echo
echo "Next: sign in to LinkedIn in that window (by hand, once), then: docker compose up -d"
