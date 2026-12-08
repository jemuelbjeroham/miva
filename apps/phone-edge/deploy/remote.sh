#!/usr/bin/env bash
# Runs ON the phone edge VM (started by deploy.sh). Reads three lines on stdin: PHONE_EDGE_TOKEN, the sudo password,
# PHONE_AUDIO_TOKEN, so none appears in argv, the environment or a file other than the owner-only shared .env.
#
#   ~/miva_phone/releases/<release>/   one unpacked release each (the last 3 are kept)
#   ~/miva_phone/shared/.env           PHONE_EDGE_TOKEN (0600), linked into every release
#   ~/miva_phone/current -> releases/<release>   what the service runs
#
# Order: unpack -> install deps -> run the tests -> (only if they pass) switch `current` -> install/restart the unit
# -> health check -> on failure, switch back to the previous release and restart it.
# Call audio: the PipeWire / WirePlumber drop-ins (deploy/pipewire, deploy/wireplumber) go to ~/.config; PipeWire is
# restarted only when they changed and no call is up. Then the miva-phone-audio unit (the call audio client).
set -euo pipefail
REL="$1"
IFS= read -r TOKEN
IFS= read -r SUDO_PW
IFS= read -r AUDIO_TOKEN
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
(umask 077 && printf 'PHONE_EDGE_TOKEN=%s\nPHONE_AUDIO_TOKEN=%s\n' "$TOKEN" "$AUDIO_TOKEN" > "$BASE/shared/.env")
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

say "call audio: virtual devices + routing"
export XDG_RUNTIME_DIR="/run/user/$(id -u)" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$(id -u)/bus"
changed=0
install_conf() {  # $1 source, $2 target dir
  mkdir -p "$2"
  if ! cmp -s "$1" "$2/$(basename "$1")"; then install -m 0644 "$1" "$2/"; changed=1; fi
}
install_conf "$R/apps/phone-edge/deploy/pipewire/60-miva-call-audio.conf" "$HOME/.config/pipewire/pipewire.conf.d"
for f in 60-miva-call-routing.conf 60-miva-hfp-only.conf; do
  install_conf "$R/apps/phone-edge/deploy/wireplumber/$f" "$HOME/.config/wireplumber/wireplumber.conf.d"
done
install_conf "$R/apps/phone-edge/deploy/wireplumber/scripts/miva-call-routing.lua" \
  "$HOME/.local/share/wireplumber/scripts"
if [ "$changed" = 1 ]; then
  if busctl --user call org.pipewire.Telephony /org/pipewire/Telephony/ag1 org.ofono.VoiceCallManager GetCalls \
       2>/dev/null | grep -q '"State"'; then
    echo "    a call is up: PipeWire not restarted (the new wiring applies after: systemctl --user restart pipewire)"
  else
    systemctl --user restart pipewire pipewire-pulse wireplumber
    sleep 3
    echo "    PipeWire + WirePlumber restarted with the MIVA call audio drop-ins (the phone reconnects, HFP only)"
  fi
fi
journalctl --user -u wireplumber --since "-1 min" --no-pager 2>/dev/null | grep -iE "miva-call-routing|lua.*error" \
  | tail -3 | sed -E 's/([0-9A-F]{2}[:_]){5}[0-9A-F]{2}/XX/g' || true
for n in miva_in miva_out; do
  pw-cli ls Node 2>/dev/null | grep -q "node.name = \"$n\"" && echo "    $n: present" || echo "    $n: MISSING"
done

AUNIT=/etc/systemd/system/miva-phone-audio.service
sed -e "s|@USER@|$(id -un)|g" -e "s|@UID@|$(id -u)|g" -e "s|@BASE@|$BASE|g" \
  "$R/apps/phone-edge/deploy/miva-phone-audio.service" > "$BASE/shared/miva-phone-audio.service"
sudo_ install -m 0644 "$BASE/shared/miva-phone-audio.service" "$AUNIT"
sudo_ systemctl daemon-reload
sudo_ systemctl enable miva-phone-audio.service >/dev/null 2>&1
sudo_ systemctl restart miva-phone-audio.service

say "health check"
for _ in $(seq 1 30); do
  if curl -sf "http://127.0.0.1:$PORT/healthz" >/dev/null; then
    systemctl --no-pager --lines=0 status miva-phone.service | head -5
    sleep 2
    echo "    miva-phone-audio: $(systemctl is-active miva-phone-audio.service)"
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
