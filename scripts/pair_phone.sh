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
# What it does:
#   1. Makes sure data/config.json has an sms_ingest_token (generates one if not)
#      and holds SMS rows for review while the app is new (sms_review_all).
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

URL="${1:-}"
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

if [ "$("$ADB" get-state 2>/dev/null || true)" != "device" ]; then
  echo "No phone connected over adb. Plug it in with USB debugging on (or pair wireless debugging), accept the prompt on the phone, and run this again." >&2
  exit 1
fi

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
# from outside the app.
OUTPUT="$("$ADB" shell am start -n "$PACKAGE/.PairActivity" --es url "$URL" --es token "$TOKEN" 2>&1)"
if echo "$OUTPUT" | grep -qiE "error|exception|denial"; then
  echo "The phone refused the pairing intent:" >&2
  echo "$OUTPUT" >&2
  echo "Open SMS Relay → Settings and enter the address ($URL) and the sms_ingest_token from $CONFIG by hand." >&2
  exit 1
fi

echo "Paired with $URL."
echo
echo "On the phone, in SMS Relay:"
echo "  1. Allow reading bank SMS. If Android says \"Restricted setting\": App info → ⋮ → Allow restricted settings, then try again."
echo "  2. Stop battery optimisation, and in App info turn on Auto-launch / allow background activity."
echo "  3. Test connection — it should say \"Connected\"."
