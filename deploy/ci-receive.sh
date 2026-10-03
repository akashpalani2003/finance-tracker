#!/bin/bash
# The only thing GitHub Actions' deploy key can run on the server.
#
# The key's authorized_keys line is
#   restrict,command="/bin/bash /opt/finance/deploy/ci-receive.sh" ssh-ed25519 … finance-tracker-ci
# (run through bash, so a deploy that changes this file's mode can never lock
# the next one out)
# so whoever holds it gets no shell, no forwarding and no other command: they can
# hand over one release tarball on stdin, and name where it goes ("live" or
# "staging") as the ssh command. Everything else is refused.
#
# A release is a .tar.gz of ./COMMIT, ./backend, ./frontend/dist and ./deploy,
# as .github/workflows/deploy.yml builds it. It's unpacked into
# <root>/releases/<commit> (the last 3 are kept; deploy/rollback.sh goes back to
# one), copied into place, and installed by deploy/remote-install.sh.
set -euo pipefail
umask 022

refuse() { echo "ci-receive: refused: $*" >&2; exit 2; }

case "${SSH_ORIGINAL_COMMAND:-}" in
  live)    TARGET=live;    ROOT=/opt/finance ;;
  staging) TARGET=staging; ROOT=/opt/finance-staging ;;
  *) refuse "the command must be 'live' or 'staging'" ;;
esac

MAX_BYTES=$((20 * 1024 * 1024))
inbox=$(mktemp -d /tmp/finance-release.XXXXXX)
trap 'rm -rf "$inbox"' EXIT
head -c $((MAX_BYTES + 1)) > "$inbox/release.tar.gz"
[ "$(stat -c %s "$inbox/release.tar.gz")" -le "$MAX_BYTES" ] || refuse "release is over 20 MB"
listing=$(tar -tvzf "$inbox/release.tar.gz" 2>/dev/null) || refuse "not a .tar.gz"

# Regular files and directories only — a symlink or hard link could point the
# copy step outside the release — and only the four expected top-level entries.
if grep -qvE '^[-d]' <<<"$listing"; then refuse "release contains links or special files"; fi
while IFS= read -r path; do
  [[ "$path" =~ ^\./?$ || "$path" =~ ^\./(COMMIT|backend(/.*)?|frontend/?|frontend/dist(/.*)?|deploy(/.*)?)$ ]] \
    || refuse "unexpected path in release: $path"
  [[ "$path" != *..* ]] || refuse "path climbs out of the release: $path"
done < <(tar -tzf "$inbox/release.tar.gz")

commit=$(tar -xzOf "$inbox/release.tar.gz" ./COMMIT 2>/dev/null | tr -d '[:space:]')
[[ "$commit" =~ ^[0-9a-f]{40}$ ]] || refuse "COMMIT is not a git commit id"
# A complete release, checked before anything is written to disk.
for required in backend/app.py backend/requirements-server.txt frontend/dist/index.html deploy/remote-install.sh; do
  grep -qxF "./$required" <<<"$(tar -tzf "$inbox/release.tar.gz")" || refuse "release is missing $required"
done

sudo install -d -o ubuntu -g finance-code -m 750 "$ROOT"
install -d "$ROOT/releases" "$ROOT/backend" "$ROOT/frontend" "$ROOT/deploy"
# The app writes only data/ (finance.service's ReadWritePaths), which must exist.
[ -d "$ROOT/data" ] || sudo install -d -o finance -g finance -m 750 "$ROOT/data"
release="$ROOT/releases/$commit"
rm -rf "$release"
mkdir -p "$release"
tar -xzf "$inbox/release.tar.gz" -C "$release" --no-same-owner --no-same-permissions

# Into place. data/, .venv and releases/ are never touched.
rsync -a --delete "$release/backend/" "$ROOT/backend/"
rsync -a --delete "$release/frontend/dist/" "$ROOT/frontend/dist/"
rsync -a --delete "$release/deploy/" "$ROOT/deploy/"

# Keep the newest three releases for rollback.
ls -1dt "$ROOT"/releases/*/ | tail -n +4 | xargs -r rm -rf

echo "release ${commit:0:7} unpacked for $TARGET"
exec bash "$ROOT/deploy/remote-install.sh" "$TARGET" "$commit"
