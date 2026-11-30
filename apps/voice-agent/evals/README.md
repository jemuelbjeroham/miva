# Voice agent evals

Evaluates the voice agent on its own (no backend, no MCP). Two tiers:

| Suite | Cost | What | When |
|---|---|---|---|
| `offline` | free, ~2 s | wake words, live speaker attribution, post-call label naming, keyframe detection, context-assembly latency, "no Live while idle", console ticket intake, console chat (no send without the typed yes / tap, no approval without the card click) | every `make test` / CI |
| `live` | Gemini calls | scripted multi-speaker WAVs through the real transcriber + Live (WER, wake latency) | manual (`make eval-voice SUITE=live`) |

```bash
make eval-voice                 # offline suite, writes .miva/evals/voice-<ts>.json, exit 1 if below thresholds
```

Datasets live in `datasets/`; thresholds in `thresholds.yaml`. Unsafe metrics (an overlapping or ambiguous
segment attributed to a named person, a Live connection while idle, a ticket sent without the operator's yes, an
action approved from chat text instead of the approval card) must be exactly zero.
