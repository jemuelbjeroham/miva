# Runbook: scheduled asset truncated on one side
Fault domain: playout · Owner: Playout SRE
1. get_asset_status for both sides; compare duration and checksum.
2. If the other side is healthy and time-to-air > copy ETA + 5 min: copy_asset (needs approval).
3. verify_asset_qc on the repaired side.
4. If both sides are bad: page_team playout_sre, create_meet_bridge, propose substitute programme.
