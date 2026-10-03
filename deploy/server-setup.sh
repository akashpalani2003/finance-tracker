#!/bin/bash
# One-time setup of the tracker server (Ubuntu 24.04 on an Oracle Always Free
# E2.1.Micro). Safe to re-run: every step checks before it changes anything.
#
#   sudo bash /opt/finance/deploy/server-setup.sh
#
# scripts/deploy.sh puts this file on the server; run it once after the first
# deploy, then deploy again. See README → "Running on the Oracle server".
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "Run with sudo." >&2; exit 1; }
export DEBIAN_FRONTEND=noninteractive

# --- Packages -----------------------------------------------------------------
# Caddy from its own repository: Ubuntu's copy lags by years, and IP-address
# certificates need a 2.11-era release.
if [ ! -f /etc/apt/sources.list.d/caddy-stable.list ]; then
  apt-get install -y -qq debian-keyring debian-archive-keyring apt-transport-https curl gnupg
  curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key \
    | gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt \
    > /etc/apt/sources.list.d/caddy-stable.list
  chmod o+r /usr/share/keyrings/caddy-stable-archive-keyring.gpg /etc/apt/sources.list.d/caddy-stable.list
  apt-get update -qq
fi
apt-get install -y -qq caddy python3-venv sqlite3 rsync

# --- The app's user and directories --------------------------------------------
# ubuntu deploys the code (read-only to the app); finance runs it and owns data/.
id finance >/dev/null 2>&1 || useradd --system --home-dir /opt/finance --no-create-home \
  --shell /usr/sbin/nologin finance
# Other projects' users share this server, so /opt/finance is closed to everyone
# but ubuntu and the finance-code group: the app's own user, and caddy for dist/.
groupadd -f finance-code
usermod -aG finance-code finance
usermod -aG finance-code caddy
install -d -o ubuntu -g finance-code -m 750 /opt/finance
install -d -o ubuntu -g ubuntu -m 755 /opt/finance/backend /opt/finance/frontend /opt/finance/deploy
install -d -o finance -g finance -m 750 /opt/finance/data
# setgid, so snapshots the finance user writes come out group ubuntu — readable
# by the Mac's backup pull (scripts/pull_backup.sh), which logs in as ubuntu.
install -d -o finance -g ubuntu -m 2750 /var/backups/finance
[ -x /opt/finance/.venv/bin/python ] || sudo -u ubuntu python3 -m venv /opt/finance/.venv

# --- Firewall -----------------------------------------------------------------
# Oracle's Ubuntu images ship their own iptables rules ending in a blanket
# REJECT, on top of the VCN security list. A port has to be open in both; these
# go in just above the REJECT. Port 80 is for certificate renewal and redirects.
for port in 80 443; do
  if ! iptables -C INPUT -p tcp --dport "$port" -m state --state NEW -j ACCEPT 2>/dev/null; then
    reject=$(iptables -L INPUT --line-numbers -n | awk '$2 == "REJECT" { print $1; exit }')
    iptables -I INPUT "${reject:-1}" -p tcp --dport "$port" -m state --state NEW -j ACCEPT
  fi
done
netfilter-persistent save >/dev/null

# --- Trim ---------------------------------------------------------------------
# Multipath and iSCSI manage network-attached storage. This server's disk is a
# plain /dev/sda with neither, so they're 40 MB of RAM doing nothing. (Re-enable
# iscsid if you ever attach an Oracle block volume in iSCSI mode.) snapd stays:
# the Oracle Cloud Agent is installed as a snap.
systemctl disable --now -q multipathd.service multipathd.socket iscsid.service iscsid.socket 2>/dev/null || true
# rpcbind serves NFS, which nothing here uses. Both firewalls already block its
# port 111; turning it off means there's nothing listening there to block.
systemctl disable --now -q rpcbind.service rpcbind.socket 2>/dev/null || true

# Cap the system log so it can never fill the disk.
install -d /etc/systemd/journald.conf.d
printf '[Journal]\nSystemMaxUse=100M\n' > /etc/systemd/journald.conf.d/finance.conf
systemctl restart systemd-journald

# --- Caddy --------------------------------------------------------------------
# The Caddyfile reads its address and password hash from finance.env, which only
# ever exists on this server.
install -d /etc/systemd/system/caddy.service.d
printf '[Service]\nEnvironmentFile=/etc/caddy/finance.env\n' > /etc/systemd/system/caddy.service.d/finance.conf
systemctl daemon-reload
if [ ! -f /etc/caddy/finance.env ]; then
  echo "Next: create /etc/caddy/finance.env (variables listed at the top of deploy/Caddyfile)." >&2
fi

echo "server setup done"
