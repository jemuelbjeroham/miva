---
id: RB-MON-001
title: Probe reports black while the feed is healthy, or the probe is offline
kind: runbook
rule_ids: [probe_disagreement, probe_offline]
fault_domain: monitoring
approved: true
---
Symptom: a monitoring probe alarms (black) but source and playout are healthy, or the probe stops reporting.
The programme is usually fine; the risk is that the channel is now unmonitored.

1. Confirm with the source and playout records that the programme is healthy (get_source_feed_health).
2. Check the probe pods on the channel: state and restart count (check_pod_status).
3. Check the probe's own health and last report time (get_probe_health).
4. If the probe pod is stuck or not running, restart the probe pod (restart_pod, needs approval).
5. If the pod runs but the probe still reports nothing, restart the probe application (restart_probe, needs approval).
6. Until it reports again, ask the operator to watch the channel on the multiviewer.
