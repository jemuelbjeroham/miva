#!/bin/sh
# Virtual desktop for Chrome: Xvfb display + PulseAudio devices. noVNC on :6080 is reached ONLY through a tunnel
# (VM: IAP; GKE: kubectl port-forward) for the one-time manual Google sign-in. Never a public port.
set -e
# GKE runs this as a non-root user on a read-only root filesystem: PulseAudio's runtime dir goes under /tmp.
if [ -n "$XDG_RUNTIME_DIR" ]; then mkdir -p "$XDG_RUNTIME_DIR" && chmod 700 "$XDG_RUNTIME_DIR"; fi
Xvfb :99 -screen 0 1920x1080x24 &
pulseaudio --start --exit-idle-time=-1
# miva_speaker: Chrome's output (meeting audio) -> captured by parec from miva_speaker.monitor
pactl load-module module-null-sink sink_name=miva_speaker sink_properties=device.description=MIVA_Speaker
# miva_voice: MIVA's voice is played here -> exposed as the virtual mic "miva_mic"
pactl load-module module-null-sink sink_name=miva_voice sink_properties=device.description=MIVA_Voice
pactl load-module module-remap-source master=miva_voice.monitor source_name=miva_mic
pactl set-default-sink miva_speaker
pactl set-default-source miva_mic
x11vnc -display :99 -forever -shared -nopw -localhost -quiet &
# GKE sets NOVNC_LISTEN=127.0.0.1:6080: reachable only through kubectl port-forward, never from another pod.
websockify --web /usr/share/novnc "${NOVNC_LISTEN:-6080}" localhost:5900 &
exec /app/.venv/bin/uvicorn miva_voice.main:app --host 0.0.0.0 --port "${PORT:-8030}"
