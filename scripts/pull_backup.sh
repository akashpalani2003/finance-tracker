#!/bin/bash
# Copy the tracker server's backups to this Mac: the one copy that lives outside
# Oracle. Each run takes a fresh snapshot first, so losing the server costs at
# most the time since the last pull.
#
#   ./scripts/pull_backup.sh            # pull now
#   ./scripts/pull_backup.sh --install  # and every day at 22:00 from now on
#
# --install copies this script and deploy/server.env into
# ~/Library/Application Support/finance-backup/ and points a launchd job at that
# copy. It can't run from here: launchd agents may not read anything under
# ~/Desktop (macOS privacy protection — README → "Why there's no auto-start").
# If the Mac is asleep at 22:00 the job runs when it wakes; if it's off, it runs
# the next day. Re-run --install after editing this script or server.env.
set -euo pipefail

SUPPORT="$HOME/Library/Application Support/finance-backup"
LABEL=com.akash.financetracker.backup
DEST="$HOME/Backups/finance"
KEEP=14

if [ "${1:-}" = "--install" ]; then
  repo="$(cd "$(dirname "$0")/.." && pwd)"
  [ -f "$repo/deploy/server.env" ] || { echo "Missing deploy/server.env" >&2; exit 1; }
  mkdir -p "$SUPPORT"
  install -m 755 "$repo/scripts/pull_backup.sh" "$SUPPORT/pull_backup.sh"
  install -m 600 "$repo/deploy/server.env" "$SUPPORT/server.env"
  plist="$HOME/Library/LaunchAgents/$LABEL.plist"
  cat > "$plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key><string>$LABEL</string>
    <key>ProgramArguments</key>
    <array>
        <string>/bin/bash</string>
        <string>$SUPPORT/pull_backup.sh</string>
    </array>
    <key>StartCalendarInterval</key>
    <dict><key>Hour</key><integer>22</integer><key>Minute</key><integer>0</integer></dict>
    <key>StandardOutPath</key><string>$SUPPORT/pull.log</string>
    <key>StandardErrorPath</key><string>$SUPPORT/pull.log</string>
</dict>
</plist>
PLIST
  launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$plist"
  echo "installed: daily at 22:00 into $DEST (log: $SUPPORT/pull.log)"
  exec "$SUPPORT/pull_backup.sh"
fi

# Running from the installed copy, server.env sits next to the script; from the
# repo, it's in deploy/.
here="$(cd "$(dirname "$0")" && pwd)"
for candidate in "$here/server.env" "$here/../deploy/server.env"; do
  # shellcheck source=/dev/null
  [ -f "$candidate" ] && { source "$candidate"; break; }
done
: "${FINANCE_HOST:?no server.env found — see deploy/server.env.example}"
KEY="${FINANCE_SSH_KEY:-$HOME/.ssh/oracle_vm}"

mkdir -p "$DEST"
SSH="ssh -i $KEY -o BatchMode=yes -o ConnectTimeout=20"
# A fresh snapshot first, so this copy is current as of now rather than of the
# server's 03:00 run. It's the same job (deploy/backup.sh: sqlite3 .backup plus an
# integrity check); it refreshes today's file and leaves the other 13 alone.
$SSH "$FINANCE_HOST" 'sudo systemctl start finance-backup.service'
rsync -a -e "$SSH" "$FINANCE_HOST:/var/backups/finance/" "$DEST/"
ls -1 "$DEST"/finance-*.db | sort -r | tail -n +$((KEEP + 1)) | while read -r old; do rm -- "$old"; done
echo "$(date '+%F %T') pulled; newest: $(ls -1 "$DEST"/finance-*.db | sort -r | head -1)"
