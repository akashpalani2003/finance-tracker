#!/bin/bash
# Copy the group Splitwise app's data from the Oracle server to this Mac. The app
# runs there as its own user, from /opt/splitwise; this is its only backup.
#
#   ./scripts/pull_splitwise_backup.sh            # pull now
#   ./scripts/pull_splitwise_backup.sh --install  # and every day at 21:00 from now on
#
# Each run asks the server for a fresh snapshot — the database, taken with
# `sqlite3 .backup` so it's consistent while the app keeps running, plus the
# web-push key, without which every phone's notifications stop — and saves it as
# ~/Backups/splitwise/splitwise-<date>.tar.gz. Nothing is installed on the server.
# It logs in as ubuntu with this Mac's own key, never the app user's, so taking
# that user's access away can't stop the backups.
#
# --install works like pull_backup.sh's: it copies this script and
# deploy/server.env into ~/Library/Application Support/splitwise-backup/, since
# launchd agents can't read ~/Desktop. Asleep at 21:00, the job runs on wake; off,
# it runs the next day. Re-run --install after editing this script or server.env.
#
# Restoring one: copy the file to the server, then as the app user
#   sudo systemctl stop splitwise_backend.service
#   tar -xzf splitwise-<date>.tar.gz -C /opt/splitwise/backend
#   sudo systemctl start splitwise_backend.service
set -euo pipefail
umask 077   # the archive holds the push private key

SUPPORT="$HOME/Library/Application Support/splitwise-backup"
LABEL=com.akash.splitwise.backup
DEST="$HOME/Backups/splitwise"
# Retention: the newest 14 daily copies, plus the first copy of every month,
# forever. Each copy is a full snapshot of the whole history, so this is about
# how far back a mistake can be undone: any day in the last two weeks, and the
# start of any month before that (~4 MB a year for the tracker, ~1 MB for
# Splitwise). The server keeps only its own last 14.
KEEP_DAILY=14

if [ "${1:-}" = "--install" ]; then
  repo="$(cd "$(dirname "$0")/.." && pwd)"
  [ -f "$repo/deploy/server.env" ] || { echo "Missing deploy/server.env" >&2; exit 1; }
  mkdir -p "$SUPPORT"
  install -m 755 "$repo/scripts/pull_splitwise_backup.sh" "$SUPPORT/pull_splitwise_backup.sh"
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
        <string>$SUPPORT/pull_splitwise_backup.sh</string>
    </array>
    <key>StartCalendarInterval</key>
    <dict><key>Hour</key><integer>21</integer><key>Minute</key><integer>0</integer></dict>
    <key>StandardOutPath</key><string>$SUPPORT/pull.log</string>
    <key>StandardErrorPath</key><string>$SUPPORT/pull.log</string>
</dict>
</plist>
PLIST
  chmod 644 "$plist"
  launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$plist"
  echo "installed: daily at 21:00 into $DEST (log: $SUPPORT/pull.log)"
  exec "$SUPPORT/pull_splitwise_backup.sh"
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
out="$DEST/splitwise-$(date +%F).tar.gz"
trap 'rm -f "$out.part"' EXIT

# Runs as root on the server. The snapshot is taken as the app's user, which owns
# the database, and checked before anything is sent back.
ssh -i "$KEY" -o BatchMode=yes -o ConnectTimeout=20 "$FINANCE_HOST" 'sudo bash -s' > "$out.part" <<'REMOTE'
set -euo pipefail
app=/opt/splitwise/backend
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
chown rama "$work"
sudo -u rama sqlite3 "$app/db.sqlite3" ".backup '$work/db.sqlite3'"
[ "$(sudo -u rama sqlite3 "$work/db.sqlite3" 'PRAGMA integrity_check')" = ok ] \
  || { echo "snapshot failed its integrity check" >&2; exit 1; }
cp -r "$app/push_keys" "$work/"
tar -C "$work" -czf - db.sqlite3 push_keys
REMOTE

tar -tzf "$out.part" | grep -qx db.sqlite3 || { echo "$(date '+%F %T') archive is missing the database" >&2; exit 1; }
mv "$out.part" "$out"
# Delete what retention doesn't keep: older than the newest $KEEP_DAILY, and not
# the first copy of its month. Names carry the date, so sorting them sorts by day.
ls -1 "$DEST"/splitwise-*.tar.gz 2>/dev/null | sort | awk -v keep="$KEEP_DAILY" '
  { file[NR] = $0
    if (match($0, /[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]/)) {
      month = substr($0, RSTART, 7)
      if (!(month in first)) first[month] = NR
    } }
  END { for (m in first) monthly[first[m]] = 1
        for (i = 1; i <= NR - keep; i++) if (!(i in monthly)) print file[i] }' |
  while read -r old; do rm -- "$old"; done
echo "$(date '+%F %T') pulled $(basename "$out") ($(du -h "$out" | cut -f1 | tr -d ' '))"
