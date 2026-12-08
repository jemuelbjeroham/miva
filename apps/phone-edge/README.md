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
| `dial_number` | `POST /calls` `{number}` | Dials an Indian number (+91 and 10 digits) or a toll-free number (1800...). Anything else: 422. |
| `dial_contact` | `POST /calls/contact` `{name, label?}` | Dials a contact from the cache. Several matches: 409 with the candidates, never a guess. |
| `list_calls` | `GET /calls` | The calls the phone has now. |
| `answer_call` | `POST /calls/answer` `{call_id?}` | Answers the ringing call. A waiting call (another call is up): the active one goes on hold. |
| `hang_up` | `POST /calls/hangup` `{call_id?}` | Hangs up one call. Several live calls and no `call_id`: 409 with the candidates. |
| `hang_up_all` | `POST /calls/hangup-all` | Hangs up every call, a conference call included. |
| `put_on_hold` | `POST /calls/hold` | Holds the active call (refused if another call is already held: that would swap). |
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

Rules in code (`desk.py`): the Indian-number rule, one call at a time (409), dials at least
`phone_edge.dial_min_interval_s` apart (429), numbers masked in logs. MIVA's MCP server adds its own policy and
approvals on top when the tools are wired in.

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

## Not yet

- MCP tools + policy entries (`actions.yaml`, `tool_access.yaml`) so MIVA's agents can call these.
- The event publisher (incoming call, call active, call ended).
- The audio bridge (SCO 8 kHz <-> Gemini Live) for two-way conversations.
