#!/usr/bin/env bash
# Get the latest code from GitHub and restart the site. Photos, tags and the password are untouched.
#   sudo bash /opt/snojrc/deploy/update.sh
set -euo pipefail
APP_DIR=/opt/snojrc

git -C "$APP_DIR" pull --ff-only
"$APP_DIR/.venv/bin/pip" install -q -r "$APP_DIR/requirements.txt"
systemctl restart snojrc
echo "Updated to: $(git -C "$APP_DIR" log -1 --format='%h %s (%cr)')"
