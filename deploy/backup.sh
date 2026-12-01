#!/bin/bash
# Daily snapshot of the tracker's data, run by finance-backup.timer as the
# finance user. Keeps the newest $KEEP; the Mac pulls copies of them
# (scripts/pull_backup.sh).
#
#   backup.sh [data-dir] [backup-dir]
#
# With no arguments it backs up the main tracker. finance-backup@<name>.service
# passes another person's directories (see deploy/add-instance.sh).
#
# sqlite3 .backup rather than cp: it copies through SQLite's backup API, so a
# write landing mid-copy can't produce a torn file the way copying the raw
# database can.
set -euo pipefail

SRC="${1:-/opt/finance/data}"
DEST="${2:-/var/backups/finance}"
KEEP=14

stamp=$(date +%F)
tmp="$DEST/.finance-$stamp.db.partial"

sqlite3 "$SRC/finance.db" ".backup '$tmp'"
# A snapshot nobody checked is a guess. Refuse to keep a damaged one.
if [ "$(sqlite3 "$tmp" 'PRAGMA integrity_check;')" != "ok" ]; then
  rm -f "$tmp"
  echo "integrity check failed; keeping yesterday's backups untouched" >&2
  exit 1
fi
mv "$tmp" "$DEST/finance-$stamp.db"

# config.json holds the phone's token and the Splitwise settings. Losing it means
# re-pairing the phone, so it travels with the database (latest copy only).
cp "$SRC/config.json" "$DEST/config.json"

# Names sort by date. Newest first; drop everything past the first $KEEP.
ls -1 "$DEST"/finance-*.db | sort -r | tail -n +$((KEEP + 1)) | xargs -r rm --
