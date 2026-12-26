---
id: RB-PLAYOUT-002
title: Playout pod crashed (one side unprotected, or the channel off air)
kind: runbook
rule_ids: [channel_unprotected, channel_off_air]
fault_domain: playout
approved: true
---
Symptom: the router reports a path lost. With one side lost the channel stays on air from the other side but has
no backup left (SEV2: one more failure is dead air). With the on-air side lost and nothing to switch to, the
channel is off air: black and silence (SEV1).
A crashed playout engine logs "exited unexpectedly (exit code 139); pod not ready", and its pod shows down.

1. Check the playout pods on the channel: which side is down, and its restart count (check_pod_status).
2. Read the playout and router logs for the crash and the changeover (query_logs).
3. Confirm what the output probes see on each side (get_probe_health).
4. Restart the crashed playout pod on the lost side (restart_pod, medium risk, needs approval). With both sides
   down, restart both; the channel is back on air once the on-air side is running again.
5. Confirm the probes are clean on both sides and the router reports protection ok.
6. The changeover does not switch back on its own: leave the channel on the side that is on air, or change back
   in a quiet moment once both sides are healthy.
