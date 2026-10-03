#!/bin/bash
# Go back to one of the last three releases ci-receive.sh kept.
#
#   ssh -i ~/.ssh/oracle_vm ubuntu@<server> bash /opt/finance/deploy/rollback.sh          # list them
#   ssh -i ~/.ssh/oracle_vm ubuntu@<server> bash /opt/finance/deploy/rollback.sh <commit>
#
# Re-running an older successful run in GitHub's Actions tab does the same from
# GitHub's side. Only code changes; data/ is never touched.
set -euo pipefail
ROOT=/opt/finance
if [ -z "${1:-}" ]; then
  echo "deployed now: $(cat $ROOT/DEPLOYED_COMMIT 2>/dev/null || echo unknown)"
  echo "releases kept (newest first):"
  ls -1t "$ROOT/releases" 2>/dev/null | sed 's/^/  /'
  exit 0
fi
release=$(ls -1d "$ROOT"/releases/"$1"*/ 2>/dev/null | head -1)
[ -n "$release" ] || { echo "no kept release starts with $1" >&2; exit 1; }
commit=$(basename "$release")
rsync -a --delete "$release/backend/" "$ROOT/backend/"
rsync -a --delete "$release/frontend/dist/" "$ROOT/frontend/dist/"
rsync -a --delete "$release/deploy/" "$ROOT/deploy/"
exec bash "$ROOT/deploy/remote-install.sh" live "$commit"
