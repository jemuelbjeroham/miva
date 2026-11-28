#!/bin/sh
# Virtual desktop for Chrome: Xvfb display + PulseAudio devices. noVNC on :6080 is reached ONLY via IAP tunnel
# (one-time manual Google sign-in). No public inbound ports on the VM.
set -e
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
websockify --web /usr/share/novnc 6080 localhost:5900 &
exec uv run --frozen --package miva-voice-agent uvicorn miva_voice.main:app --host 0.0.0.0 --port 8030
