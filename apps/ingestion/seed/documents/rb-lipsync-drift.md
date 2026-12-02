---
id: RB-PLY-LIPSYNC
title: Lip-sync drift on a channel path
kind: runbook
doc_type: runbook
tags: [lipsync, frame_sync]
---
# Lip-sync drift on a channel path

Symptom: the probe's lip-sync alarm rises on one path (audio late), viewers see lips out of sync. Usually the frame
synchroniser on that path lost its reference and the audio alignment drifts over a minute or so.

![Lip-sync offset climbing after a reference loss](images/lipsync-drift.png)

1. Confirm on the wall that only one path drifts; the other path should read about 0 ms.
2. Check the frame sync logs on that path for "reference unstable".
3. If the path is on air and the other path is clean, ask the shift lead to approve a changeover.
4. Restart the frame sync on the drifting path (restart_pod, system frame_sync; needs approval).
5. Watch the offset return to 0 ms, then change back if you changed over.

| Offset | Severity | Action |
|---|---|---|
| under +45 ms | none | watch |
| +45 to +100 ms | warning | raise a ticket |
| over +100 ms | critical | bridge + restart frame sync |
