# MIVA UI

Operator console (React + Vite). Scaffold with:
```bash
npm create vite@latest . -- --template react-ts && npm i
```
Screens: channel wall · push-to-talk + live transcript · pending-approval card · incident timeline ·
fault-injection panel (calls the simulator)

Talks to: backend (`VITE_BACKEND_URL`, REST + WS `/events`), voice agent (`VITE_VOICE_URL`, WS `/voice/{session}`),
simulator (`VITE_SIMULATOR_URL`, fault panel only). Node/npm, not part of the uv workspace. · agent activity feed (which agent is doing what).
