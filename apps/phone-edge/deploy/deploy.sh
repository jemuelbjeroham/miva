#!/usr/bin/env bash
# Deploy miva_phone to the phone edge VM (make phone-deploy). Runs on the Mac.
#   1. pack the repo's files (git-tracked + new, not ignored; the UI is left out) into one release tarball
#   2. scp it to the VM (key login: JEM_DEBIAN_SSH_KEY), together with nothing secret
#   3. run deploy/remote.sh there: deps, tests, switch, systemd unit, health check, rollback on failure
# Reads from .env: JEM_DEBIAN_IP, JEM_DEBIAN_USERNAME, JEM_DEBIAN_SSH_KEY, JEM_DEBIAN_PASSWORD (sudo on the VM),
# PHONE_EDGE_TOKEN, PHONE_AUDIO_TOKEN. Secrets go over ssh stdin only, never argv.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
env_get() { grep -E "^$1=" .env | head -1 | cut -d= -f2-; }
HOST="$(env_get JEM_DEBIAN_IP)"
VM_USER="$(env_get JEM_DEBIAN_USERNAME)"
KEY="$(env_get JEM_DEBIAN_SSH_KEY)"
KEY="${KEY/#\~/$HOME}"
for v in HOST VM_USER KEY; do [ -n "${!v}" ] || { echo "missing $v in .env" >&2; exit 1; }; done
for s in PHONE_EDGE_TOKEN PHONE_AUDIO_TOKEN; do
  [ -n "$(env_get $s)" ] || { echo "missing $s in .env" >&2; exit 1; }
done
SSH=(-i "$KEY" -o BatchMode=yes -o IdentitiesOnly=yes -o ConnectTimeout=10)

REL="$(date -u +%Y%m%dT%H%M%SZ)-$(git rev-parse --short HEAD)$(git diff --quiet HEAD -- . 2>/dev/null || echo -dirty)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
TGZ="$WORK/miva_phone-$REL.tgz"

echo "==> pack $REL"
git ls-files -co --exclude-standard -z \
  | while IFS= read -r -d '' f; do [ -e "$f" ] && [[ "$f" != apps/ui/* ]] && printf '%s\0' "$f"; done \
  | COPYFILE_DISABLE=1 tar --no-xattrs --no-mac-metadata --null -czf "$TGZ" -T -  # no macOS metadata for GNU tar
echo "    $(du -h "$TGZ" | cut -f1)"

echo "==> scp to $VM_USER@$HOST"
scp -q "${SSH[@]}" "$TGZ" "$VM_USER@$HOST:/tmp/"
scp -q "${SSH[@]}" apps/phone-edge/deploy/remote.sh "$VM_USER@$HOST:/tmp/miva_phone-remote.sh"

echo "==> install on the VM"
printf '%s\n%s\n%s\n' "$(env_get PHONE_EDGE_TOKEN)" "$(env_get JEM_DEBIAN_PASSWORD)" "$(env_get PHONE_AUDIO_TOKEN)" \
  | ssh "${SSH[@]}" "$VM_USER@$HOST" "bash /tmp/miva_phone-remote.sh '$REL'; rc=\$?; rm -f /tmp/miva_phone-remote.sh; exit \$rc"
