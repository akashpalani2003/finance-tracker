#!/bin/bash
# Start the Finance Tracker dashboard.
#
# Binds to localhost only. Phone access goes through Tailscale, which proxies
# 127.0.0.1 and reaches the phone on home Wi-Fi *and* mobile data — see the
# "Use it on your phone" section of the README. Keeping this on loopback means
# the dashboard isn't readable by anyone else on the home network.
#
# To expose it on the local network instead (e.g. Tailscale is down):
#   HOST=0.0.0.0 ./run.sh
cd "$(dirname "$0")"

# Only an IP address counts. HOST is a common name: conda's base environment
# exports HOST=arm64-apple-darwin20.0.0, which uvicorn can't bind to and dies
# with "[Errno 8] nodename nor servname provided".
BIND=127.0.0.1
if [[ "${HOST:-}" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]]; then
  BIND="$HOST"
fi
exec ./.venv/bin/uvicorn backend.app:app --host "$BIND" --port "${PORT:-8000}"
