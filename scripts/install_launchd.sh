#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LABEL="com.healthcalsync.agent"
PLIST_PATH="$HOME/Library/LaunchAgents/${LABEL}.plist"
INTERVAL_SECONDS="${INTERVAL_SECONDS:-3600}"
PYTHON_BIN="${PYTHON_BIN:-$(command -v python3)}"

mkdir -p "$HOME/Library/LaunchAgents" "$REPO_DIR/logs"

cat > "$PLIST_PATH" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${LABEL}</string>
  <key>WorkingDirectory</key>
  <string>${REPO_DIR}</string>
  <key>ProgramArguments</key>
  <array>
    <string>${PYTHON_BIN}</string>
    <string>-m</string>
    <string>health_cal_sync</string>
    <string>sync</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PYTHONPATH</key>
    <string>${REPO_DIR}/src</string>
  </dict>
  <key>StartInterval</key>
  <integer>${INTERVAL_SECONDS}</integer>
  <key>RunAtLoad</key>
  <true/>
  <key>StandardOutPath</key>
  <string>${REPO_DIR}/logs/launchd.out.log</string>
  <key>StandardErrorPath</key>
  <string>${REPO_DIR}/logs/launchd.err.log</string>
</dict>
</plist>
EOF

launchctl bootout "gui/$(id -u)/${LABEL}" >/dev/null 2>&1 || true
launchctl bootstrap "gui/$(id -u)" "$PLIST_PATH"
echo "Installed and started LaunchAgent ${LABEL} (every ${INTERVAL_SECONDS}s)."
echo "Logs: ${REPO_DIR}/logs/launchd.out.log"
echo "To remove: launchctl bootout gui/$(id -u)/${LABEL} && rm -f ${PLIST_PATH}"
