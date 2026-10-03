#!/bin/bash
# The manual fallback for deploying the tracker to its Oracle server. Normally a
# push to main deploys by itself (.github/workflows/deploy.yml); use this when
# GitHub Actions is down.
#
#   ./scripts/deploy.sh
#
# Like the workflow, it only deploys a commit that is on GitHub's main: it
# refuses to run with uncommitted changes or with a HEAD that isn't on
# origin/main, so the server never runs code GitHub doesn't have.
#
# The server is too small to build the frontend (and doesn't need Node at all),
# so it's built here and only the result goes over: backend/ without tests or
# caches, frontend/dist, and deploy/. Nothing in data/ is ever sent — the
# server's data belongs to the server. Then deploy/remote-install.sh on the
# server restarts the app and checks it answers. Run the tests first; the server
# has no test dependencies.
#
# The server address lives in deploy/server.env (gitignored); copy
# deploy/server.env.example to start. See README → "Running on the Oracle server".
set -euo pipefail
cd "$(dirname "$0")/.."

ENV_FILE=deploy/server.env
if [ ! -f "$ENV_FILE" ]; then
  echo "Missing $ENV_FILE — copy deploy/server.env.example and fill it in." >&2
  exit 1
fi
# shellcheck source=/dev/null
source "$ENV_FILE"
: "${FINANCE_HOST:?set FINANCE_HOST in $ENV_FILE}"
KEY="${FINANCE_SSH_KEY:-$HOME/.ssh/oracle_vm}"
SSH="ssh -i $KEY -o BatchMode=yes"

git fetch -q origin main
if [ -n "$(git status --porcelain)" ]; then
  echo "Uncommitted changes — commit and push to main first (that also deploys it)." >&2
  exit 1
fi
if ! git merge-base --is-ancestor HEAD origin/main; then
  echo "HEAD ($(git rev-parse --short HEAD)) isn't on GitHub's main — push it first." >&2
  exit 1
fi
COMMIT=$(git rev-parse HEAD)

(cd frontend && npm run build --silent >/dev/null)
echo "frontend built"

# rsync creates only the last directory of a destination, so make sure the
# parents exist (they do after server-setup.sh; this covers the first deploy).
# /opt/finance itself stays closed to other users (see server-setup.sh).
$SSH "$FINANCE_HOST" 'sudo install -d -o ubuntu -g finance-code -m 750 /opt/finance &&
  sudo install -d -o ubuntu -g ubuntu /opt/finance/backend /opt/finance/frontend /opt/finance/deploy'

RSYNC=(rsync -az --delete -e "$SSH")
"${RSYNC[@]}" --exclude '__pycache__/' --exclude '*.pyc' --exclude 'tests/' \
  backend/ "$FINANCE_HOST:/opt/finance/backend/"
"${RSYNC[@]}" frontend/dist/ "$FINANCE_HOST:/opt/finance/frontend/dist/"
"${RSYNC[@]}" --exclude 'server.env' deploy/ "$FINANCE_HOST:/opt/finance/deploy/"
echo "files copied"

if ! $SSH "$FINANCE_HOST" 'test -x /opt/finance/.venv/bin/python'; then
  echo "Server not set up yet. Run once:  $SSH $FINANCE_HOST sudo bash /opt/finance/deploy/server-setup.sh"
  echo "then run this script again."
  exit 1
fi
$SSH "$FINANCE_HOST" bash /opt/finance/deploy/remote-install.sh live "$COMMIT"
