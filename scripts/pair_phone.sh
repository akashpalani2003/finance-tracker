#!/bin/bash
# Pair the SMS Relay app on the phone with the tracker, from this Mac.
#
#   ./scripts/pair_phone.sh                       # the Oracle server in deploy/server.env
#                                                 # (FINANCE_URL, else the IP in FINANCE_HOST),
#                                                 # else `tailscale serve status` (old setup)
#   ./scripts/pair_phone.sh https://203.0.113.10
#
# The token comes from this Mac's data/config.json. On the server setup that file
# is the one copied to the server, so both sides hold the same token.
#
# Another person's tracker on the same server (deploy/add-instance.sh):
#
#   ./scripts/pair_phone.sh --instance sam --senders EXBANK
#   ./scripts/pair_phone.sh --instance sam --mode live
#
#   --instance  their name on the server. Their address, token and settings are
#               read from the server; data/config.json here isn't touched.
#   --senders   their bank's sender ids, comma-separated. Needed the first time.
#   --mode      capture (log messages, create nothing) or live. Left alone if
#               omitted, except that "off" becomes capture.
# It refuses a phone whose relay is already paired with a different tracker, so
# the wrong phone on the cable can't be repointed. REPAIR=1 overrides.
#
# What it does:
#   1. Makes sure the tracker's config has an sms_ingest_token (generates one if
#      not) and holds SMS rows for review while the app is new (sms_review_all).
#   2. Installs the relay APK if it has been built and the phone is connected.
#   3. Hands the address and token to the app over adb, so the token is never
#      typed on the phone and never printed here.
#
# The phone needs USB debugging (or wireless debugging) switched on and this Mac
# allowed. Re-running is safe: an existing token is kept.
set -euo pipefail
cd "$(dirname "$0")/.."

CONFIG="${CONFIG:-data/config.json}"
APK="${APK:-android/app/build/outputs/apk/debug/app-debug.apk}"
PACKAGE="com.akash.smsrelay"

URL=""; INSTANCE=""; SENDERS=""; MODE=""
while [ $# -gt 0 ]; do
  case "$1" in
    --instance) INSTANCE="${2:?--instance needs a name}"; shift 2 ;;
    --senders) SENDERS="${2:?--senders needs a list}"; shift 2 ;;
    --mode) MODE="${2:?--mode needs capture or live}"; shift 2 ;;
    -*) echo "Unknown option: $1" >&2; exit 2 ;;
    *) URL="$1"; shift ;;
  esac
done
if [ -z "$INSTANCE" ]; then
  if [ -n "$SENDERS$MODE" ]; then
    echo "--senders and --mode go with --instance. For your own tracker they're in config.json." >&2
    exit 2
  fi
else
  # These end up in command lines on the server and on the phone, so keep them plain.
  [[ "$INSTANCE" =~ ^[a-z][a-z0-9]{1,15}$ ]] || { echo "Instance name must be 2-16 lowercase letters or digits." >&2; exit 2; }
  allowed='^[A-Za-z0-9_. ,-]+$'
  [[ -z "$SENDERS" || "$SENDERS" =~ $allowed ]] || { echo "Sender ids may use letters, digits, spaces, . _ - and commas." >&2; exit 2; }
  case "$MODE" in ""|capture|live) ;; *) echo "--mode is capture or live." >&2; exit 2 ;; esac
fi

ADB="$(command -v adb || true)"
if [ -z "$ADB" ]; then
  for candidate in "${ANDROID_HOME:-}/platform-tools/adb" /opt/homebrew/share/android-commandlinetools/platform-tools/adb; do
    if [ -x "$candidate" ]; then ADB="$candidate"; break; fi
  done
fi
if [ -z "$ADB" ]; then
  echo "adb not found. Install it with the Android command-line tools (see README → Importing from bank SMS)." >&2
  exit 1
fi

need_phone() {
  if [ "$("$ADB" get-state 2>/dev/null || true)" != "device" ]; then
    echo "No phone connected over adb. Plug it in with USB debugging on (or pair wireless debugging), accept the prompt on the phone, and run this again." >&2
    exit 1
  fi
}

if [ -n "$INSTANCE" ]; then
  [ -f deploy/server.env ] || { echo "Missing deploy/server.env (see deploy/server.env.example)." >&2; exit 1; }
  # shellcheck source=/dev/null
  source deploy/server.env
  : "${FINANCE_HOST:?deploy/server.env has no FINANCE_HOST}"
  KEY="${FINANCE_SSH_KEY:-$HOME/.ssh/oracle_vm}"
  on_server() { ssh -i "$KEY" -o BatchMode=yes -o ConnectTimeout=20 "$FINANCE_HOST" "$@"; }

  # Both checks come before anything on the server changes.
  need_phone
  if [ -z "$URL" ]; then
    SITE="$(on_server "sudo sed -n 's/^\\([a-z0-9.-]*\\) {\$/\\1/p' /etc/caddy/sites/finance-$INSTANCE.caddy" </dev/null | head -1)"
    [ -n "$SITE" ] || { echo "No site for '$INSTANCE' on the server. Set it up with deploy/add-instance.sh first." >&2; exit 1; }
    URL="https://$SITE"
  fi
  # Only the address is picked out of the app's settings; the rest goes nowhere.
  PAIRED="$("$ADB" shell run-as "$PACKAGE" cat shared_prefs/relay.xml </dev/null 2>/dev/null \
    | sed -n 's/.*<string name="url">\([^<]*\)<\/string>.*/\1/p' || true)"
  if [ -n "$PAIRED" ] && [ "$PAIRED" != "$URL" ] && [ "${REPAIR:-0}" != 1 ]; then
    echo "This phone's relay is already paired with $PAIRED, not $URL." >&2
    echo "Check it's ${INSTANCE}'s phone. To repoint it anyway: REPAIR=1 $0 --instance $INSTANCE" >&2
    exit 1
  fi
fi

if [ -z "$URL" ] && [ -f deploy/server.env ]; then
  # FINANCE_URL is the tracker's address once it has a hostname. Without one, it
  # answers on https://<ip>, taken from FINANCE_HOST (ubuntu@<ip>).
  URL="$(sed -n 's/^FINANCE_URL=//p' deploy/server.env | head -1 | tr -d "\"'")"
  if [ -z "$URL" ]; then
    URL="$(sed -n 's/^FINANCE_HOST=.*@//p' deploy/server.env | head -1)"
    [ -n "$URL" ] && URL="https://$URL"
  fi
fi
if [ -z "$URL" ]; then
  TAILSCALE="$(command -v tailscale || echo /Applications/Tailscale.app/Contents/MacOS/Tailscale)"
  URL="$("$TAILSCALE" serve status 2>/dev/null | grep -Eo 'https://[A-Za-z0-9.-]+\.ts\.net' | head -1 || true)"
fi
if [ -z "$URL" ]; then
  echo "Couldn't work out the tracker's address (no deploy/server.env, no 'tailscale serve')." >&2
  echo "Pass it instead: $0 https://<server address>" >&2
  exit 1
fi

# Token and review setting, written without disturbing anything else in the file.
APP_SENDERS=""   # empty: the app keeps its own setting, which defaults to your bank
if [ -n "$INSTANCE" ]; then
  # Their config.json is readable only by their own user, so it's edited as them.
  # It prints the token, then the sender list; both are captured, never shown.
  REPLY_LINES="$(on_server "sudo -u finance-$INSTANCE python3 - /var/lib/finance/$INSTANCE/config.json '$SENDERS' '$MODE'" <<'PY'
import json, os, secrets, sys

path, senders, mode = sys.argv[1:4]
with open(path) as f:
    config = json.load(f)
if senders:
    config["sms_senders"] = [s.strip() for s in senders.split(",") if s.strip()]
if not config.get("sms_senders"):
    sys.exit("No bank senders set for this tracker yet: pass --senders.")
if mode:
    config["sms_ingest_mode"] = mode
elif config.get("sms_ingest_mode", "off") == "off":
    config["sms_ingest_mode"] = "capture"
config.setdefault("sms_review_all", True)
if not config.get("sms_ingest_token"):
    config["sms_ingest_token"] = secrets.token_urlsafe(32)
    print("Generated a new sms_ingest_token.", file=sys.stderr)
with open(path + ".new", "w") as f:
    json.dump(config, f, indent=2, ensure_ascii=False)
    f.write("\n")
os.chmod(path + ".new", 0o640)
os.replace(path + ".new", path)
print("SMS import on the server: " + config["sms_ingest_mode"], file=sys.stderr)
print(config["sms_ingest_token"])
print(",".join(config["sms_senders"]))
PY
)"
  TOKEN="$(sed -n 1p <<<"$REPLY_LINES")"
  APP_SENDERS="$(sed -n 2p <<<"$REPLY_LINES")"
  [ -n "$TOKEN" ] && [ -n "$APP_SENDERS" ] || { echo "The server didn't return a token and senders." >&2; exit 1; }
  [[ "$APP_SENDERS" =~ $allowed ]] || { echo "sms_senders on the server has characters this script won't pass to the phone." >&2; exit 1; }
else
  TOKEN="$(./.venv/bin/python - "$CONFIG" <<'PY'
import json, secrets, sys
from pathlib import Path

path = Path(sys.argv[1])
config = json.loads(path.read_text()) if path.exists() else {}
changed = False
if not config.get("sms_ingest_token"):
    config["sms_ingest_token"] = secrets.token_urlsafe(32)
    changed = True
    print("Generated a new sms_ingest_token.", file=sys.stderr)
if "sms_review_all" not in config:
    # Everything the phone sends waits for a tick until the relay has earned trust.
    config["sms_review_all"] = True
    changed = True
if changed:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config, indent=2, ensure_ascii=False) + "\n")
print(config["sms_ingest_token"])
PY
)"
fi

need_phone

if [ -f "$APK" ]; then
  # Braces matter: macOS's bash 3.2 reads the bytes of a following "…" as part
  # of the variable name and dies under set -u.
  echo "Installing ${APK}…"
  "$ADB" install -r "$APK" >/dev/null
elif ! "$ADB" shell pm path "$PACKAGE" >/dev/null 2>&1; then
  echo "The relay isn't installed and $APK hasn't been built. Build it with: (cd android && ./gradlew assembleDebug)" >&2
  exit 1
fi

# PairActivity only accepts callers holding android.permission.DUMP — the adb
# shell does, no app on the phone can — so this is the one way to set the token
# from outside the app. adb joins the words into one line for the phone's shell,
# so the sender list (which may hold spaces) is quoted a second time.
EXTRA=()
[ -n "$APP_SENDERS" ] && EXTRA=(--es senders "'$APP_SENDERS'")
OUTPUT="$("$ADB" shell am start -n "$PACKAGE/.PairActivity" --es url "$URL" --es token "$TOKEN" ${EXTRA[@]+"${EXTRA[@]}"} 2>&1)"
if echo "$OUTPUT" | grep -qiE "error|exception|denial"; then
  echo "The phone refused the pairing intent:" >&2
  echo "$OUTPUT" >&2
  echo "Open SMS Relay → Settings and enter the address ($URL) and the sms_ingest_token from the tracker's config.json by hand." >&2
  exit 1
fi

echo "Paired with $URL."
[ -n "$APP_SENDERS" ] && echo "Bank senders: $APP_SENDERS"
echo
echo "On the phone, in SMS Relay:"
echo "  1. Allow reading bank SMS. If Android says \"Restricted setting\": App info → ⋮ → Allow restricted settings, then try again."
echo "  2. Stop battery optimisation, and in App info turn on Auto-launch / allow background activity."
echo "  3. Test connection — it should say \"Connected\"."
