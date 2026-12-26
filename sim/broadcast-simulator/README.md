# Broadcast simulator (not MIVA)

A small simulated broadcast estate that behaves like a real one, so MIVA has something real to watch, alarm on and
fix. Everything here is simulated: fictional channel names, no real vendor, station or host.

## What it is
- **6 channels** (CH-01, 02, 04, 07, 09, 11). Each has two identical paths, A (main) and B (backup), in signal order:
  `source → playout → frame_sync → audio → encoder`, with a probe on the encoder output. Side A is on air until a
  changeover.
- **LINK-1**, a satellite contribution feed. CH-09 takes it as its input, so a link fault hits LINK-1, CH-09 A and
  CH-09 B together. **STU-1** is a studio test card.
- **Real picture and sound**: each of the 14 multiviewer sources is one long-running ffmpeg that plays its channel's
  playlist in real time. The clips are open-licence films and NASA footage, with ad breaks between programmes
  ([media/CREDITS.md](media/CREDITS.md)). Each stream is 426×240 HLS at `/live/<source>/index.m3u8`, about 4 s behind.
- **Faults change the real media without a restart**: black, mute, audio delay and pixelation are filter commands
  sent to the running ffmpeg.
- **Probes measure the media**: mean luma (black), freezedetect (freeze), short-term loudness and L/R peaks
  (silence, loudness). Lip-sync and transport-stream continuity errors come from the path's model, as real probes
  get them from a watermark and TR 101 290.
- **Alarms wait before they raise or clear**, calibrated on the library: black after 10 s, freeze after about 15 s,
  silence after 4 s, lip-sync beyond ±45 ms (critical beyond 100 ms).
- **It reports like real systems**: component logs every 2 s to the backend's `POST /ingest/batch`, health samples
  on `GET /health`, the multiviewer on `GET /multiviewer` and `WS /multiviewer/stream`, and the inventory on
  `GET /inventory/topology`. A component also writes a one-off line when it breaks (for example "clip not found on
  media server; playing black").

```
make sim-media     # once: download + build the video library (needs ffmpeg: brew install ffmpeg)
make sim           # http://localhost:8001  (SIM_MEDIA=0: no ffmpeg, measurements modelled; SIM_EMIT=0: no logs)
```

## Breaking it (demo)
| Command | Breaks | Default target | What the console shows | Fix |
|---|---|---|---|---|
| `make chaos-encoder` | encoder starved: bitrate collapse, continuity errors | CH-01 A | blocky picture, MACROBLOCKING alarm | restart `encoder` |
| `make chaos-playout` | playout can't find the clip: plays black | CH-11 A | black + silent on air, BLACK and SILENCE alarms | restart `playout` |
| `make chaos-monitoring` | the probe reports a freeze that isn't there | CH-02 A | picture fine, FROZEN alarm | restart `probe` |
| `make chaos-lipsync` | frame sync loses reference: audio drifts to +160 ms over 40 s | CH-04 A | lips out of sync, LIP-SYNC alarm | restart `frame_sync` |
| `make chaos-mute` | audio processor mutes the programme | CH-07 A | picture fine, no sound, SILENCE alarm | restart `audio` |

- **Extras**: `chaos-encoder-crash`, `chaos-link` (LINK-1 and both CH-09 paths), `chaos-loud`.
- **Pod crashes (the interview demo)**: CH-11 has an automatic changeover unit (`auto_changeover` in
  `estate.yaml`): when the on-air side loses signal and the other side is fine, it puts the other side on air at
  once, and it does not switch back on its own. The router reports each channel's protection every round
  (`protection`: ok | lost | on_air_down | none), which MIVA's `channel_unprotected` (floor SEV2) and
  `channel_off_air` (floor SEV1) rules read.

  | Command | What breaks | What the wall shows | MIVA rule | Fix |
  |---|---|---|---|---|
  | `make chaos-pod-crash` | side A's playout pod crashes (exit 139, pod not ready) | CH-11 A black + silent (NO SIGNAL), B takes air | `channel_unprotected`: SEV2 | restart `playout` side A |
  | `make chaos-pod-crash-both` | both sides' playout pods crash | CH-11 A and B no signal, off air | `channel_off_air`: SEV1 | restart `playout` (both sides) |

  On GKE: `make gke-chaos S=pod-crash` / `S=pod-crash-both` / `S=clear` (runs the CLI in the simulator's pod).
- **Targeting**: `CH=CH-07` and `SIDE=A|B|both` aim a scenario somewhere else.
- **Status and reset**: `make chaos` lists the scenarios and what is broken; `make chaos-clear [CH=..]` puts
  everything back (no faults, and side A on air again).
- **Buttons**: the chaos panel at <http://localhost:8001/chaos> does the same with clicks.
- **The fix**: MIVA's `restart_pod` tool, or `POST /pods/restart?channel=&system=`.
  `POST /control/changeover?channel=&side=B` puts the backup on air.
- **The earlier catalogue still works**: `POST /faults/{asset_truncated_side_b|source_feed_loss|...}?channel=`, so
  detector rules and scenario evals keep their names.

## Code
| Module | Does |
|---|---|
| `estate.yaml` / `estate.py` | channels, paths, components, playlists, wall layouts |
| `faults.py` | faults on components, the earlier catalogue, restart (clears a component's faults) |
| `model.py` | faults → impairments per source (black, silent, pixelate, audio delay, gain) |
| `renderer.py` | ffmpeg per source: plays, applies impairments live, parses measurements; `NullRenderer` without ffmpeg |
| `probes.py` | measurements → alarms and meters, with hold times |
| `engine.py` | the 1 s tick, SourceState, logs, health, topology, changeover |
| `chaos.py` | the scenarios and the `make chaos-*` CLI |
| `media_fetch.py` | `make sim-media`: download, checksum, cut and transcode the library |

Tests: `uv run pytest sim` (no ffmpeg needed).
