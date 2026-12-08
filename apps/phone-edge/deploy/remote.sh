#!/usr/bin/env bash
# Runs ON the phone edge VM (started by deploy.sh). Reads two lines on stdin: PHONE_EDGE_TOKEN, then the sudo
# password, so neither appears in argv, the environment or a file other than the owner-only shared .env.
#
#   ~/miva_phone/releases/<release>/   one unpacked release each (the last 3 are kept)
#   ~/miva_phone/shared/.env           PHONE_EDGE_TOKEN (0600), linked into every release
#   ~/miva_phone/current -> releases/<release>   what the service runs
#
# Order: unpack -> install deps -> run the tests -> (only if they pass) switch `current` -> install/restart the unit
# -> health check -> on failure, switch back to the previous release and restart it.
set -euo pipefail
REL="$1"
IFS= read -r TOKEN
IFS= read -r SUDO_PW
BASE="$HOME/miva_phone"
R="$BASE/releases/$REL"
TGZ="/tmp/miva_phone-$REL.tgz"
PORT="${PHONE_PORT:-8050}"
sudo_() { printf '%s\n' "$SUDO_PW" | sudo -S -p '' "$@"; }
say() { printf '\n==> %s\n' "$*"; }

say "unpack $REL"
mkdir -p "$R" "$BASE/shared"
tar -xzf "$TGZ" -C "$R"
rm -f "$TGZ"
(umask 077 && printf 'PHONE_EDGE_TOKEN=%s\n' "$TOKEN" > "$BASE/shared/.env")
ln -sfn "$BASE/shared/.env" "$R/.env"

export PATH="$HOME/.local/bin:$PATH"
if ! command -v uv >/dev/null; then
  say "install uv"
  curl -LsSf https://astral.sh/uv/install.sh | sh
fi

say "dependencies + tests"
cd "$R"
uv sync --package miva-phone-edge --frozen --quiet
uv run --no-sync python -m pytest -q -p no:cacheprovider apps/phone-edge/tests
uv sync --package miva-phone-edge --frozen --no-dev --quiet  # the running service carries no test tools

PREV="$(readlink "$BASE/current" 2>/dev/null || true)"
say "switch current -> $REL (previous: ${PREV:-none})"
ln -sfn "$R" "$BASE/current"

UNIT=/etc/systemd/system/miva-phone.service
sed -e "s|@USER@|$(id -un)|g" -e "s|@UID@|$(id -u)|g" -e "s|@BASE@|$BASE|g" \
  "$R/apps/phone-edge/deploy/miva-phone.service" > "$BASE/shared/miva-phone.service"
sudo_ install -m 0644 "$BASE/shared/miva-phone.service" "$UNIT"
sudo_ systemctl daemon-reload
sudo_ systemctl enable miva-phone.service >/dev/null 2>&1
sudo_ systemctl restart miva-phone.service

say "health check"
for _ in $(seq 1 30); do
  if curl -sf "http://127.0.0.1:$PORT/healthz" >/dev/null; then
    systemctl --no-pager --lines=0 status miva-phone.service | head -5
    ls -1dt "$BASE"/releases/* | tail -n +4 | xargs -r rm -rf  # keep the last 3 releases
    say "deployed $REL"
    exit 0
  fi
  sleep 1
done

say "miva-phone did not become healthy: rolling back"
journalctl -u miva-phone.service -n 30 --no-pager || true
if [ -n "$PREV" ] && [ -d "$PREV" ]; then
  ln -sfn "$PREV" "$BASE/current"
  sudo_ systemctl restart miva-phone.service
  say "rolled back to $(basename "$PREV")"
fi
exit 1
