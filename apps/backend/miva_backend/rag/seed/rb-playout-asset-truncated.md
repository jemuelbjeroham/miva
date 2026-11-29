---
id: RB-PLAYOUT-001
title: Asset shorter than its scheduled slot (truncated file)
kind: runbook
rule_ids: [asset_duration_mismatch]
fault_domain: playout
approved: true
---
Symptom: playout reports an asset whose duration is well below the slot (duration_delta_s > 30).
Usually a failed or partial transfer to one side's asset store; the other side often has a good copy.

1. Check which side is affected and whether that side is on air (get_asset_status).
2. Compare the asset's duration and checksum on side A and side B (get_asset_status, verify_asset_qc).
3. If the other side's copy is good, copy it across before the slot airs (copy_asset, needs approval).
4. Re-run QC on the copied file (verify_asset_qc).
5. If both sides are bad, page playout SRE and prepare a replacement programme with the scheduler.
