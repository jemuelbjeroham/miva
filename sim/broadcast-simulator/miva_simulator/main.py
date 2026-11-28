"""Simulated broadcast systems: schedule, A/B asset stores, source feeds, monitoring probes.

TODO(day1):
- In-memory state (later Firestore) seeded from `seed.py`.
- Background task emitting LogEvents to Pub/Sub topic `miva-logs` every ~2s.
- Fault injection endpoints that mutate state AND change the emitted logs.
- Read endpoints used by the agent's mock adapters.
"""

from fastapi import FastAPI

from .faults import FaultType, inject

app = FastAPI(title="MIVA simulator")


@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True}


@app.post("/faults/{fault}")
def inject_fault(fault: FaultType, channel: str = "CH07") -> dict:
    return inject(fault, channel)


# TODO: GET /schedule, GET /assets/{channel}/{program}, GET /sources/{channel}, GET /probes/{channel},
#       POST /assets/copy (takes real time, reports progress), POST /assets/qc
