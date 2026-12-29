"""Chaos scenarios: ready-made ways to break the estate for a demo, and the CLI that runs them.

    make chaos                      list the scenarios and what is broken right now
    make gke-chaos S=encoder-crash CH=CH-07 [SIDE=A]   the same on GKE: any scenario, aimed at any channel / side
    make chaos-lipsync              break it (default channel); CH=CH-07 SIDE=B to aim elsewhere
    make chaos-clear                put everything back (CH=CH-04 for one channel)

Each scenario breaks ONE component. What the console shows comes from the probes measuring the real picture and
sound, never from the scenario itself. The `fix` line is for the person running the demo; MIVA is not told.
Run directly: uv run --package miva-simulator python -m miva_simulator.chaos <name|list|status|clear> [--channel]
"""

from __future__ import annotations

import argparse
import os
import sys

import httpx
from miva_contracts.estate import ChaosScenario, EstateStatus

SCENARIOS: dict[str, ChaosScenario] = {
    s.name: s
    for s in (
        ChaosScenario(
            name="encoder",
            title="Encoder starved",
            area="encoder",
            description="The main encoder's output bitrate collapses: the picture breaks up into blocks and the "
            "transport stream shows continuity errors.",
            kind="encoder_degraded",
            channel="CH-01",
            fix="Restart the encoder on the channel (or change over to side B).",
        ),
        ChaosScenario(
            name="playout",
            title="Playout plays black",
            area="playout",
            description="The main playout server cannot find the clip it should play and goes to black and silence "
            "on air (the probe alarms after 10 s of black, 4 s of silence).",
            kind="playout_black",
            channel="CH-11",
            fix="Restart playout on the channel (or change over to side B).",
        ),
        ChaosScenario(
            name="monitoring",
            title="Probe reports a freeze that is not there",
            area="monitoring",
            description="The output probe on the main path reports a frozen picture (alarm after about 15 s). The "
            "picture is fine: the probe is wrong.",
            kind="probe_false_freeze",
            channel="CH-02",
            fix="Restart the probe on the channel.",
        ),
        ChaosScenario(
            name="lipsync",
            title="Lip-sync drift",
            area="lipsync",
            description="The frame sync on the main path loses its reference and the audio drifts late, to about "
            "+160 ms over 40 s. Watch the actors' lips.",
            kind="lipsync_drift",
            channel="CH-04",
            params={"target_ms": 160.0, "ramp_s": 40.0},
            fix="Restart the frame sync on the channel.",
        ),
        ChaosScenario(
            name="mute",
            title="Audio muted",
            area="audio",
            description="The audio processor on the main path mutes the programme audio. The picture is fine.",
            kind="audio_mute",
            channel="CH-07",
            fix="Restart the audio processor on the channel.",
        ),
        # the interview demo: a playout pod crashes on one side (on air from the backup, unprotected) or on both
        # (off air). CH-11 has an automatic changeover unit (estate.yaml), so one side going down is caught by B.
        ChaosScenario(
            name="pod-crash",
            title="Playout pod crash (one side)",
            area="playout",
            description="Side A's playout pod crashes (engine exit 139, pod not ready): side A goes to black and "
            "silence. The changeover unit puts side B on air at once; the channel stays on air with no backup left.",
            kind="playout_crash",
            channel="CH-11",
            fix="Restart the playout pod on side A (then change back to side A if wanted).",
        ),
        ChaosScenario(
            name="pod-crash-both",
            title="Playout pod crash (both sides)",
            area="playout",
            description="The playout pods on both sides crash at once: no side has a picture, so the changeover "
            "unit has nothing to switch to and the channel is off air (black and silence).",
            kind="playout_crash",
            channel="CH-11",
            side=None,
            fix="Restart the playout pods on the channel (both sides).",
        ),
        # extras (not part of the five-step demo)
        ChaosScenario(
            name="source-loss",
            title="Video source lost",
            area="source",
            description="The main path's source input loses its signal: side A goes to no signal at the very start "
            "of the chain; everything downstream (playout, frame sync, audio, encoder) has nothing to carry.",
            kind="source_feed_loss",
            channel="CH-04",
            fix="Restart the source on the channel (or change over to side B).",
        ),
        ChaosScenario(
            name="encoder-crash",
            title="Encoder crash",
            area="encoder",
            description="The main encoder process dies: no signal at the output.",
            kind="encoder_crash",
            channel="CH-01",
            fix="Restart the encoder, or change over to side B.",
        ),
        ChaosScenario(
            name="link",
            title="Satellite link lost",
            area="link",
            description="The launch feed's satellite link loses lock: the feed and both paths of the channel it "
            "feeds go to no signal.",
            kind="link_loss",
            channel="LINK-1",
            side=None,
            fix="Restart the link receiver (source) on LINK-1.",
        ),
        ChaosScenario(
            name="loud",
            title="Loudness out of spec",
            area="audio",
            description="The output runs about 12 LU above the house level, as when a hot commercial airs.",
            kind="loud_ad",
            channel="CH-02",
            fix="Restart playout on the channel.",
        ),
    )
}

DEMO = ("encoder", "playout", "monitoring", "lipsync", "mute")


def _url(arg: str | None) -> str:
    return (arg or os.environ.get("SIMULATOR_URL") or "http://localhost:8001").rstrip("/")


def _print_status(st: EstateStatus) -> None:
    print(f"media: {st.media} · renderers running: {st.renderers_running}/{st.sources}")
    print("on air: " + ", ".join(f"{ch} {side}" for ch, side in sorted(st.on_air.items())))
    if not st.faults:
        print("faults: none (the estate is healthy)")
        return
    print("faults:")
    for f in st.faults:
        params = ", ".join(f"{k}={v:g}" for k, v in f.params.items())
        print(
            f"  {f.id}  {f.kind:<20} {f.component_id:<20} since {f.started_at:%H:%M:%S}"
            + (f"  ({params})" if params else "")
        )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="chaos", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("what", nargs="?", default="list", help="scenario name, or list | status | clear")
    ap.add_argument("--channel", "-c", default=None, help="target channel (default: the scenario's)")
    ap.add_argument("--side", "-s", default=None, choices=["A", "B", "both"])
    ap.add_argument("--url", default=None, help="simulator URL (default $SIMULATOR_URL or http://localhost:8001)")
    a = ap.parse_args(argv)
    base = _url(a.url)
    try:
        with httpx.Client(base_url=base, timeout=10) as http:
            if a.what in ("list", "status"):
                if a.what == "list":
                    print("scenarios (make chaos-<name> [CH=..] [SIDE=A|B|both]):")
                    for s in SCENARIOS.values():
                        star = "*" if s.name in DEMO else " "
                        print(f" {star} {s.name:<14} {s.channel:<7} {s.title}")
                    print(" * = the five-step demo\n")
                _print_status(EstateStatus.model_validate(http.get("/status").raise_for_status().json()))
                return 0
            if a.what == "clear":
                params = {"channel": a.channel} if a.channel else {}
                gone = http.delete("/faults", params=params).raise_for_status().json()
                print(
                    f"cleared {len(gone.get('cleared', []))} fault(s) "
                    + (f"on {a.channel}" if a.channel else "everywhere")
                )
                return 0
            if a.what not in SCENARIOS:
                print(f"unknown scenario {a.what!r}; one of: {', '.join(SCENARIOS)}", file=sys.stderr)
                return 2
            params = {}
            if a.channel:
                params["channel"] = a.channel
            if a.side:
                params["side"] = a.side
            res = http.post(f"/chaos/{a.what}", params=params)
            if res.status_code >= 400:
                print(f"simulator refused: {res.json().get('detail', res.text)}", file=sys.stderr)
                return 1
            s = SCENARIOS[a.what]
            out = res.json()
            print(f"{s.title}: {s.description}")
            for f in out["faults"]:
                print(f"  injected {f['id']} {f['kind']} on {f['component_id']}")
            print(f"  fix (for you, not MIVA): {s.fix}")
            return 0
    except httpx.ConnectError:
        print(f"cannot reach the simulator at {base}: start it with `make sim`", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
