#!/bin/bash
# Runs on the tracker server at the end of every scripts/deploy.sh, as ubuntu.
# Brings packages, systemd units and the Caddyfile in line with what was just
# copied, then restarts the app and waits for it to answer.
set -euo pipefail
cd /opt/finance

# Python packages: only when the pinned list changed. pip on a 1 GB machine is
# the slowest part of a deploy, and almost no deploy changes it.
want=$(sha256sum backend/requirements-server.txt | cut -d' ' -f1)
if [ "$want" != "$(cat .venv/.requirements-sha 2>/dev/null || true)" ]; then
  .venv/bin/pip install -q --disable-pip-version-check -r backend/requirements-server.txt
  echo "$want" > .venv/.requirements-sha
  echo "python packages updated"
fi

changed=0
for unit in finance.service finance-backup.service finance-backup.timer; do
  if ! cmp -s "deploy/$unit" "/etc/systemd/system/$unit"; then
    sudo install -m 644 "deploy/$unit" "/etc/systemd/system/$unit"
    changed=1
  fi
done
[ "$changed" = 1 ] && sudo systemctl daemon-reload
sudo systemctl enable -q --now finance-backup.timer
sudo systemctl enable -q finance.service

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

sudo systemctl restart finance
for _ in $(seq 30); do
  if curl -fs -o /dev/null http://127.0.0.1:8000/api/categories; then
    echo "finance: up"
    exit 0
  fi
  sleep 0.5
done
echo "finance: not answering after restart" >&2
sudo journalctl -u finance -n 30 --no-pager >&2
exit 1
