# MIVA caller agent (`miva_caller`, :8040)

MIVA phones the on-call person when an incident pages. Paging incidents are the ones `policies/severity.yaml` marks
`page: true`: SEV1 (on air now) and SEV2 (on air soon). If nobody answers, MIVA phones the next person on the rota.

```
backend caller_agent ──MCP phone_call──▶ MCP server ──POST /calls──▶ caller agent ──REST──▶ Twilio ──▶ phone
        ▲                                                                   │
        └──────────── POST /calls/events (timeline + activity) ◀────────────┘
```

- **Who is phoned is decided in code.** The backend's `caller_agent` takes the owning team's primary, then its
  secondary, from `policies/oncall.yaml`. No model is involved.
- **Phone numbers stay in this service.** The rest of MIVA names people by email. Numbers live only in
  `policies/phone_directory.yaml`, which is gitignored; the committed template is
  `phone_directory.example.yaml`. Logs and results show a name or a masked number (`+44…123`).
- **What MIVA says is fixed text built from the incident's fields** (`script.py`). The alarm summary is untrusted,
  so links, addresses and phone-like digits are removed before it is read out. It never decides anything.
- **Escalation down the ladder** (`desk.py`):
  - No answer, busy or failed: the next person is phoned.
  - Without a public URL: the first person who answers counts as reached.
  - With a public URL: MIVA asks the person to press 1. Pressing 1 acknowledges the incident and stops the
    ladder. Pressing 2, or answering without pressing a key, moves to the next person.
- **Limits:**
  - One call request per incident per `caller.dedupe_s`, and at most `caller.max_requests_per_incident`.
  - The MCP dispatcher applies the kill switch, the per-incident action limit and the audit log.
  - Tests and the demo use simulated calls: `caller.enabled` is False by default, and then the MCP server only logs
    the call.

## Setup

1. Put `TWILIO_ACCOUNT_SID` and `TWILIO_AUTH_TOKEN` in `.env`.
2. Create `policies/phone_directory.yaml` from the template and add each person's email, name and phone number in
   E.164 format.
3. Give MIVA a number with `python -m miva_caller number --buy --country US`. This buys a number and writes it into
   the directory as `caller_id`. A trial account's one number comes out of its trial credit.
4. **Trial accounts** can only call verified numbers, and they play a trial notice before MIVA speaks. To verify a
   number, run `python -m miva_caller verify EMAIL`: Twilio phones that person, who keys in the printed code. You can
   also do this in the Twilio console under *Phone Numbers > Verified Caller IDs*. To call another country, enable it
   under *Voice > Settings > Geo permissions*.
5. Place a real test call with `make call-test EMAIL=you@example.com`. It speaks the brief and prints each status
   until the call ends.
6. To let incidents place real calls, set `caller.enabled = True` in `libs/config/miva_config/config.py`, then run
   `make caller`.
7. To enable keypad acknowledgement, set `caller.public_url` to an HTTPS address that Twilio can reach (a tunnel such
   as ngrok or cloudflared locally, or the Cloud Run URL when deployed). The webhooks check `X-Twilio-Signature`
   using the auth token.

## Routes

| Route | Who calls it | What it does |
|---|---|---|
| `POST /calls` | MCP server (bearer `MEET_BOT_TOKEN`) | `PhoneCallRequest` → `PhoneCallResult`. The first attempt is placed before replying. |
| `GET /calls/{id}` | bearer | `PhoneCall`: each attempt, who answered and who acknowledged. |
| `POST /twilio/calls/{id}/status` | Twilio (signed) | Call status updates. Without a public URL the status is polled instead. |
| `POST /twilio/calls/{id}/keypad` | Twilio (signed) | The key the person pressed, and the TwiML MIVA says back. |

## Not yet

- Two-way conversation during the call, using Gemini Live over Twilio Media Streams. This needs a public WSS endpoint.
- Answering-machine detection and voicemail.
- An SMS with the console link.
- Call records are kept in memory, so this service runs as a single instance. The incident timeline is the durable
  record.
