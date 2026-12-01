#!/bin/bash
# Give another person their own tracker on this server.
#
#   sudo bash /opt/finance/deploy/add-instance.sh <name> <port> <site>
#   sudo bash /opt/finance/deploy/add-instance.sh sam 8002 samfinance.duckdns.org
#
# <name>  short lowercase id. Their Linux user is finance-<name>, and it is also
#         who they are in the group Splitwise app unless SPLITWISE_USER says
#         otherwise (a username, display name or numeric id).
# <port>  loopback port for their API (8000 is the main tracker, 8001 staging,
#         5002/5003 the Splitwise app). Each person needs a different one.
# <site>  the hostname their phone uses. Point its DNS (e.g. DuckDNS) at this
#         server first so Caddy can get a certificate.
#
# They run the same code as the main tracker (/opt/finance), so every deploy
# updates them too — deploy/remote-install.sh restarts every instance it finds
# in /etc/finance/instances. What's theirs alone:
#   /var/lib/finance/<name>              database + config.json (mode 750, their user only)
#   /etc/finance/instances/<name>.env    PORT and FINANCE_DATA_DIR
#   /etc/caddy/sites/finance-<name>.caddy  their address and password hash
#   /var/backups/finance-<name>          daily snapshots, pulled by the Mac
# None of it is in the repo.
#
# Safe to re-run: existing config, data and password are kept. To change the
# password, re-run with NEW_PASSWORD=1. They get no shell account.
set -euo pipefail
umask 022
[ "$(id -u)" = 0 ] || { echo "Run with sudo." >&2; exit 1; }
[ $# = 3 ] || { sed -n '2,4p' "$0" | sed 's/^# \{0,1\}//' >&2; exit 2; }

NAME="$1"; PORT="$2"; SITE="$3"
[[ "$NAME" =~ ^[a-z][a-z0-9]{1,15}$ ]] || { echo "name must be 2-16 lowercase letters/digits" >&2; exit 2; }
[[ "$PORT" =~ ^[0-9]+$ ]] && [ "$PORT" -ge 1024 ] && [ "$PORT" -le 65535 ] || { echo "bad port: $PORT" >&2; exit 2; }
case "$PORT" in 8000|8001|5002|5003|2019) echo "port $PORT is taken by something else on this server" >&2; exit 2 ;; esac
[[ "$SITE" =~ ^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$ && "$SITE" == *.* ]] || { echo "site must be a hostname" >&2; exit 2; }

USER_NAME="finance-$NAME"
DATA="/var/lib/finance/$NAME"
ENV_FILE="/etc/finance/instances/$NAME.env"
SITE_FILE="/etc/caddy/sites/finance-$NAME.caddy"
BACKUPS="/var/backups/finance-$NAME"
SPLITWISE_USER="${SPLITWISE_USER:-$NAME}"

[ -f /etc/systemd/system/finance-user@.service ] \
  || { echo "finance-user@.service isn't installed yet: deploy the current code first." >&2; exit 1; }
for other in /etc/finance/instances/*.env; do
  [ -e "$other" ] && [ "$other" != "$ENV_FILE" ] || continue
  if grep -qx "PORT=$PORT" "$other"; then echo "port $PORT is already used by $(basename "$other" .env)" >&2; exit 2; fi
done

# --- User and directories ------------------------------------------------------
id "$USER_NAME" >/dev/null 2>&1 || useradd --system --home-dir "$DATA" --no-create-home \
  --shell /usr/sbin/nologin "$USER_NAME"
# Read access to the code, which is closed to everyone outside finance-code.
usermod -aG finance-code "$USER_NAME"
install -d -o root -g root -m 755 /var/lib/finance /etc/finance /etc/finance/instances
install -d -o "$USER_NAME" -g "$USER_NAME" -m 750 "$DATA"
# setgid ubuntu, like /var/backups/finance, so the Mac's pull (as ubuntu) can read them.
install -d -o "$USER_NAME" -g ubuntu -m 2750 "$BACKUPS"

printf 'PORT=%s\nFINANCE_DATA_DIR=%s\n' "$PORT" "$DATA" > "$ENV_FILE"
chmod 644 "$ENV_FILE"

# --- Their config.json (only if they don't have one) ---------------------------
# Splitwise from the app on this same server, every import held for a tick while
# it's new to them, and from the moment it goes live (no backfill: the first run
# writes the floor). No bank SMS — that's per bank and paired per phone. No
# YuLife pot, which also hides the YuLife tab.
if [ ! -f "$DATA/config.json" ]; then
  sudo -u "$USER_NAME" python3 - "$DATA/config.json" "$SPLITWISE_USER" <<'PY'
import json, sys
path, who = sys.argv[1], sys.argv[2]
config = {
    "splitwise_api_url": "http://127.0.0.1:5002/api",
    "splitwise_user": int(who) if who.isdigit() else who,
    "splitwise_sync_mode": "live",
    "splitwise_sync_at": "21:00",
    "splitwise_review_all": True,
    "sms_ingest_mode": "off",
    "yulife_categories": [],
}
with open(path, "w") as f:
    json.dump(config, f, indent=2, ensure_ascii=False)
    f.write("\n")
PY
  chmod 640 "$DATA/config.json"
  echo "wrote $DATA/config.json"
else
  echo "kept existing $DATA/config.json"
fi

# --- Their address and password ------------------------------------------------
hash_password() {   # bcrypt, cost 8 like the main site: Caddy checks it on every request
  python3 -W ignore -c 'import crypt, sys
print(crypt.crypt(sys.stdin.readline().rstrip("\n"), crypt.mksalt(crypt.METHOD_BLOWFISH, rounds=256)))' 2>/dev/null \
    || caddy hash-password   # cost 14: slower first load, still fine
}
if [ ! -f "$SITE_FILE" ] || [ "${NEW_PASSWORD:-0}" = 1 ]; then
  read -rsp "Password for $NAME's tracker: " pw1; echo
  read -rsp "Same again: " pw2; echo
  [ -n "$pw1" ] && [ "$pw1" = "$pw2" ] || { echo "passwords empty or different; nothing changed" >&2; exit 1; }
  HASH=$(printf '%s\n' "$pw1" | hash_password)
  unset pw1 pw2
  [[ "$HASH" == \$2* ]] || { echo "couldn't hash the password" >&2; exit 1; }
else
  HASH=$(sed -n "s/^.*import finance-app [0-9]* [a-z0-9]* \"\\(.*\\)\"\$/\\1/p" "$SITE_FILE" | head -1)
  [ -n "$HASH" ] || { echo "couldn't read the password hash in $SITE_FILE; re-run with NEW_PASSWORD=1" >&2; exit 1; }
fi
tmp=$(mktemp)
cat > "$tmp" <<CADDY
# $NAME's tracker. Written by /opt/finance/deploy/add-instance.sh; the rules are
# the finance-app snippet in /etc/caddy/Caddyfile, shared with the main site.
$SITE {
	import finance-app $PORT $NAME "$HASH"
}
CADDY
install -o root -g caddy -m 640 "$tmp" "$SITE_FILE"
rm -f "$tmp"

# --- Start it ------------------------------------------------------------------
systemctl daemon-reload
systemctl enable -q "finance-user@$NAME.service"
systemctl restart "finance-user@$NAME.service"
systemctl enable -q --now "finance-backup@$NAME.timer"
up=0
for _ in $(seq 30); do
  if curl -fs -o /dev/null "http://127.0.0.1:$PORT/api/categories"; then up=1; break; fi
  sleep 0.5
done
[ "$up" = 1 ] || { journalctl -u "finance-user@$NAME" -n 30 --no-pager >&2; echo "finance-user@$NAME isn't answering" >&2; exit 1; }
echo "finance-user@$NAME: up on 127.0.0.1:$PORT"

# A reload keeps the old config if the new one is broken, so the main site can't go down here.
systemctl reload caddy
echo "caddy: serving https://$SITE"

# --- Checks --------------------------------------------------------------------
if [ "$(getent ahostsv4 "$SITE" | awk 'NR==1 {print $1}')" = "" ]; then
  echo "note: $SITE doesn't resolve yet; Caddy keeps retrying the certificate until it does." >&2
fi
if sudo -u finance test -r "$DATA/config.json" 2>/dev/null; then
  echo "WARNING: the main tracker's user can read $DATA" >&2
fi
# Users fenced off from loopback (rama: only DNS and Splitwise) can't reach the new
# port either — their rules allow listed ports and reject the rest.
if iptables -S OUTPUT | grep -q 'uid-owner .* -j REJECT'; then
  echo "loopback fences for other users already cover port $PORT"
fi
echo "done. Next: open https://$SITE, log in as '$NAME', press Sync on the Splitwise card."
