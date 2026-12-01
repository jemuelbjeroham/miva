---
id: RB-SOURCE-001
title: Contribution feed lost or audio silent
kind: runbook
rule_ids: [source_feed_loss, audio_silence]
fault_domain: source
approved: true
---
Symptom: the source reports signal lost, or programme audio stays below -60 dBFS.
If the affected side is on air, viewers see black or hear silence: treat as SEV1.

1. Check the feed health on both sides (get_source_feed_health).
2. Check recent errors for the encoder and the contribution link (query_logs).
3. Check the source pods on the channel: state and restart count (check_pod_status).
4. If the backup side's feed is healthy, switch the channel input to it (switch_source_input, high risk, needs approval).
5. Ask the contribution provider to confirm the link; note the ticket on the incident.
6. Once restored, confirm audio levels and probe status before switching back.
