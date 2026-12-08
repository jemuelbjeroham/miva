# miva_phone: the Linux phone edge (`apps/phone-edge`, :8050)

Runs on the Debian VM that holds the Bluetooth dongle and drives MIVA's paired phone. The VM is the phone's
hands-free unit (HFP); the phone owns the call.

```
MIVA ──HTTP (bearer PHONE_EDGE_TOKEN)──▶ miva_phone ──D-Bus──▶ PipeWire Telephony   (dial, calls, hang up)
                                                     ├────────▶ obexd PBAP           (contacts, call history)
                                                     └────────▶ BlueZ                (connect / disconnect)
```

## Tools

| Tool (operation id) | Route | What it does |
|---|---|---|
| `dial_number` | `POST /calls` `{number}` | Dials an Indian number (+91 and 10 digits), a toll-free number (1800...) or a carrier / service short code (121, 198, 1909). Emergency and helpline codes (100-109x, 112, 181, 1930, 14567) and anything else: 422. |
| `dial_contact` | `POST /calls/contact` `{name, label?}` | Dials a contact from the cache. Several matches: 409 with the candidates, never a guess. |
| `list_calls` | `GET /calls` | The calls the phone has now. |
| `answer_call` | `POST /calls/answer` `{call_id?}` | Answers the ringing call. A waiting call (another call is up): the active one goes on hold. |
| `hang_up` | `POST /calls/hangup` `{call_id?}` | Hangs up one call. Several live calls and no `call_id`: 409 with the candidates. |
| `hang_up_all` | `POST /calls/hangup-all` | Hangs up every call, a conference call included. Sent to the gateway, so it also ends a call the edge cannot list while the call audio is up. |
| `put_on_hold` | `POST /calls/hold` | Holds the active call (refused if another call is already held: that would swap). PipeWire 1.4.2 only swaps two calls, so holding the only call is refused (501). |
| `release_on_hold` | `POST /calls/unhold` | Resumes the held call; an active call, if any, goes on hold (the phone swaps them). |
| `send_tones` | `POST /calls/tones` `{tones}` | Keypad presses on the active call (IVR menus, extensions): 0-9, *, #, A-D. Only the count is logged. |
| `get_missedcalls` | `GET /calls/missed?limit=10` | Missed calls, newest first (PBAP `mch`). |
| `last_called` | `GET /calls/last` | The last number dialled from the phone (PBAP `och`). |
| `get_contacts` | `GET /contacts?refresh=false` | The whole contacts cache (pulled from the phone first if empty). |
| `get_number` | `GET /contacts/{name}/number` | A contact's numbers with labels. Pulls the phonebook on first use. |
| `refresh_contacts` | `POST /contacts/refresh` | Pulls the phonebook again (PBAP `pb`). |
| `connect_bluetooth` | `POST /bluetooth/connect` | Connects the paired phone and waits for its telephony. |
| `disconnect_bluetooth` | `POST /bluetooth/disconnect` | Disconnects the phone. |
| `phone_status` | `GET /status` | Adapter, phone, telephony, audio link, calls, contacts cache. |

Calls are read from the gateway's `org.ofono.VoiceCallManager.GetCalls`: PipeWire 1.4.2 creates each call object
(`agN/callM`, `Dial` returns its path) but never lists it in the root `GetManagedObjects`, so reading only that sees
no call, no call events, and no hang-up (found and fixed 2026-12-09; `tests/test_telephony_dbus.py`).

Rules in code (`desk.py`): the Indian-number rule, one call at a time (409), dials at least
`phone_edge.dial_min_interval_s` apart (429), numbers masked in logs. MIVA reaches these routes through the MCP
server's `miva-phone-mcp` (`apps/mcp-server/miva_mcp/phone/`, endpoint `/phone/agents/sre/mcp`), which adds its own
policy on top: risk tiers in `policies/actions.yaml`, a person approves every call action, the same Indian-number
rule before an approval is even asked for, and keypad digits never echoed back. `stream_events` stays an SSE route
for the phone events listener; it is not a tool.

## Events (`miva_phone/events/`)

The phone's state as CloudEvents 1.0 from the catalogue in `libs/contracts/miva_contracts/events.py`
(`type = com.miva.<name>`, `source = miva-edge`, `subject = call/<call_id>` or phone / contacts / history / command,
`seq` per subject).

```
D-Bus signals ──wake──▶ watcher ──snapshot──▶ tracker (diff) ──▶ publisher ──▶ live stream  GET /events (SSE)
desk commands ─────────────────────────────────────────────────▶ publisher ──▶ Kafka outbox (JSONL per topic)
                                                                    outbox ──relay──▶ Kafka (compose, on the Mac)
```

- **Watcher**: PipeWire Telephony signals (session bus) and BlueZ device changes (system bus) wake it; it also polls
  every `phone_edge.events_poll_s`. The **tracker** compares snapshots and emits phone.*, audio.*, call.* events.
  It knows who did what from the desk's notes: `initiated_by` / `answered_by: miva`, `hung_up_by_miva`,
  `rejected_by_miva`, `reason: requested`. Each call gets a MIVA `call_id` (the phone reuses call1, call2...); `line`
  is the phone's id that the call routes take.
- **Desk** events: `command.failed` (any failed command), `call.dtmf_sent`, `contacts.synced`, `history.synced`.
- **Live stream** `GET /events?types=call.,phone.`: the `direct` events, as Server-Sent Events (`id`, `event`, `data`).
  Reconnect with `Last-Event-ID` to replay. A client that falls behind is cut off, never waited for.
  `GET /events/recent?limit=&type=` lists the last events of every kind.
- **Kafka outbox** `~/.local/share/miva_phone/outbox/<topic>.jsonl` (owner-only): every event as the Kafka record it
  will become (`topic`, `key` = call_id or subject, `headers` content-type `application/cloudevents+json`, `value` =
  the event, `offset`). Rotated by size.
- **Relay** (`relay.py`, aiokafka): produces the outbox to Kafka at `phone_edge.kafka_bootstrap` (the Mac's
  `192.168.64.1:9094`, compose Kafka's EDGE listener), idempotent, `acks=all`, in order. Its position per topic is in
  `outbox/relay.json` (owner-only), so a restart resumes. While Kafka is down the events wait in the outbox and the
  relay retries (1, 2, 4 ... 30 s), then catches up from the files. At least once: a half-sent batch is sent again;
  the listener drops the second copy by event id. `GET /events/relay`: connected, sent, lag, last error.
  `kafka_bootstrap: None` turns it off (events stay in the outbox).
- Agent events (`agent.*`, `transcript.segment`, `call.summary_ready`) are in the catalogue; `miva-agent` emits them.

Watch it live: `curl -N -H "Authorization: Bearer $PHONE_EDGE_TOKEN" http://<vm>:8050/events`.

## The VM

- Debian 13 (arm64), BlueZ 5.82, PipeWire 1.4 + WirePlumber 0.5 (native HFP hands-free role, `org.pipewire.Telephony`),
  obexd for PBAP, lingering enabled for the user so the session bus is always up.
- **oFono must not be installed**: it would take the hands-free profile away from PipeWire.
- The phone is paired once by hand (`bluetoothctl`). The first phonebook pull asks on the phone to allow access to
  contacts and call history: allow it, and tick "don't ask again".
- Contacts cache: `~/.local/share/miva_phone/contacts.json` (0600). Contacts never leave the VM except in the answer to
  the request that asked for them.

## Deploy

`make phone-deploy` (from the Mac; reads `JEM_DEBIAN_IP`, `JEM_DEBIAN_USERNAME`, `JEM_DEBIAN_SSH_KEY`,
`JEM_DEBIAN_PASSWORD` for sudo, and `PHONE_EDGE_TOKEN` from `.env`):

1. packs the repo into a release tarball and copies it with `scp`;
2. on the VM (`deploy/remote.sh`): unpacks to `~/miva_phone/releases/<release>`, `uv sync`, **runs the tests**;
3. only if they pass: points `~/miva_phone/current` at the release and installs / restarts the systemd unit
   `miva-phone.service` (a system unit running as the user, with the user's session bus);
4. health check; if it fails, switches back to the previous release. The last 3 releases are kept.

On the VM: `systemctl status miva-phone`, `journalctl -u miva-phone -f`. From the Mac: `make phone-status`.

## Call audio (`miva_phone/audio/`, `deploy/pipewire/`, `deploy/wireplumber/`)

The VM is the phone's hands-free unit only: `60-miva-hfp-only.conf` sets `bluez5.roles = [ hfp_hf ]`, so the phone
cannot connect A2DP and its media audio never reaches the VM. Only calls do.

```
bluez_input.*  (the caller)        -> miva_in  (virtual speaker) -> pw-record -> miva-phone-audio -> WebSocket -> miva-wss
bluez_output.* (what they hear)    <- miva_out (virtual mic)     <- pw-play   <- miva-phone-audio <- WebSocket <-
```

- `pipewire/60-miva-call-audio.conf`: the two virtual devices (null sinks, mono, never the default device).
- `wireplumber/scripts/miva-call-routing.lua` + `60-miva-call-routing.conf`: EVERY call is wired to MIVA when its
  streams appear (default metadata `target.object`). `monitor.bluez.rules` cannot do it: the call streams are made by
  PipeWire's bluez5 plugin, not WirePlumber's monitor. Remembered targets are off for them.
- `miva_phone.audio` (systemd `miva-phone-audio`): follows this edge's call events; one WebSocket per connected call
  to `phone_edge.audio_ws_url` (bearer `PHONE_AUDIO_TOKEN`), reconnecting while the call lasts. No number crosses it.
- `make phone-deploy` installs all of it and restarts PipeWire only when a file changed and no call is up.

Check during a call: `pw-link -l | grep -E 'bluez|miva'` (no link to the built-in device), and miva-wss's
`call audio heard` log line (seconds with sound). Logs: `journalctl -u miva-phone-audio -f`.

## Not yet

- Wiring the SRE console's voice agent to `miva-phone-mcp` (the tools exist; no agent connects to them yet).
- TLS + SASL between the relay and Kafka (plaintext on the local network for now).
- MIVA talking on calls: `miva-wss`'s `live` agent (Gemini Live) is built but off; it needs its golden eval cases
  (evals/run.py NOT_EVALUATED: phone_call) and your OK for the paid model before `PHONE_AUDIO__AGENT=live`.
- Failover: taking a call yourself through the Mac when MIVA is unreachable.
