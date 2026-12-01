#!/bin/bash
# Runs on the tracker server after new code has been put in place — by
# deploy/ci-receive.sh (GitHub Actions) or scripts/deploy.sh (the Mac fallback).
# Brings packages, systemd units and the Caddyfile in line with that code, then
# restarts the app and waits for it to answer.
#
#   remote-install.sh [live|staging] [commit]
#
# staging is a second copy in /opt/finance-staging on 127.0.0.1:8001 with its own
# venv and data/, used to check a deploy against the live app before switching.
# It has no public address, no backups and no Caddy site.
set -euo pipefail
TARGET="${1:-live}"
COMMIT="${2:-}"
case "$TARGET" in
  live)    ROOT=/opt/finance;         SERVICE=finance;         PORT=8000 ;;
  staging) ROOT=/opt/finance-staging; SERVICE=finance-staging; PORT=8001 ;;
  *) echo "remote-install.sh: target must be live or staging" >&2; exit 2 ;;
esac
cd "$ROOT"

[ -x .venv/bin/python ] || python3 -m venv .venv

# Python packages: only when the pinned list changed. pip on a 1 GB machine is
# the slowest part of a deploy, and almost no deploy changes it.
want=$(sha256sum backend/requirements-server.txt | cut -d' ' -f1)
if [ "$want" != "$(cat .venv/.requirements-sha 2>/dev/null || true)" ]; then
  .venv/bin/pip install -q --disable-pip-version-check -r backend/requirements-server.txt
  echo "$want" > .venv/.requirements-sha
  echo "python packages updated"
fi

changed=0
install_unit() {   # install_unit <name> <content-file>
  if ! cmp -s "$2" "/etc/systemd/system/$1"; then
    sudo install -m 644 "$2" "/etc/systemd/system/$1"
    changed=1
  fi
}
if [ "$TARGET" = live ]; then
  for unit in finance.service finance-backup.service finance-backup.timer \
              finance-user@.service finance-backup@.service finance-backup@.timer; do
    install_unit "$unit" "deploy/$unit"
  done
else
  # The live unit, pointed at the staging directory and port.
  staged=$(mktemp)
  sed -e 's|/opt/finance|/opt/finance-staging|g' -e 's|--port 8000|--port 8001|' \
      -e 's|^Description=.*|Description=Finance tracker API, staging copy (uvicorn)|' \
      deploy/finance.service > "$staged"
  install_unit finance-staging.service "$staged"
  rm -f "$staged"
fi
[ "$changed" = 1 ] && sudo systemctl daemon-reload
sudo systemctl enable -q "$SERVICE.service"

if [ "$TARGET" = live ]; then
  sudo systemctl enable -q --now finance-backup.timer
  if ! cmp -s deploy/Caddyfile /etc/caddy/Caddyfile; then
    sudo install -m 644 deploy/Caddyfile /etc/caddy/Caddyfile
    # Without finance.env the Caddyfile has no address to serve; server-setup.sh
    # says how to create it. A changed finance.env needs `systemctl restart caddy`:
    # a reload re-reads the Caddyfile but not the environment.
    if [ -f /etc/caddy/finance.env ]; then
      sudo systemctl reload-or-restart caddy
      echo "caddy config updated"
    fi
  fi
fi

[ -n "$COMMIT" ] && echo "$COMMIT" > DEPLOYED_COMMIT

wait_up() {   # wait_up <service> <port>
  for _ in $(seq 30); do
    if curl -fs -o /dev/null "http://127.0.0.1:$2/api/categories"; then
      echo "$1: up${COMMIT:+ at ${COMMIT:0:7}}"
      return 0
    fi
    sleep 0.5
  done
  echo "$1: not answering after restart" >&2
  sudo journalctl -u "$1" -n 30 --no-pager >&2
  return 1
}

sudo systemctl restart "$SERVICE"
wait_up "$SERVICE" "$PORT"

# Other people's trackers run this same code (deploy/finance-user@.service), so
# they restart onto it too. Each one has an env file naming its port; none is
# listed in the repo. add-instance.sh creates them.
status=0
if [ "$TARGET" = live ]; then
  for env in /etc/finance/instances/*.env; do
    [ -e "$env" ] || continue
    name=$(basename "$env" .env)
    port=$(sed -n 's/^PORT=//p' "$env" | head -1)
    sudo systemctl restart "finance-user@$name"
    wait_up "finance-user@$name" "$port" || status=1
  done
fi
exit "$status"
