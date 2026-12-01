"""The simulator's HTTP API (no ffmpeg) and the renderer's filter commands / measurement parsing."""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("SIM_MEDIA", "0")
os.environ.setdefault("SIM_EMIT", "0")

from fastapi.testclient import TestClient  # noqa: E402
from miva_simulator.model import CLEAN, Impairments  # noqa: E402
from miva_simulator.renderer import FfmpegRenderer  # noqa: E402


def test_chaos_status_restart_and_clear_over_http():
    from miva_simulator.main import app, sim

    sim.clear()
    with TestClient(app) as c:
        assert {s["name"] for s in c.get("/chaos/scenarios").json()} >= {
            "encoder",
            "playout",
            "monitoring",
            "lipsync",
            "mute",
        }
        out = c.post("/chaos/lipsync", params={"channel": "CH-07"}).json()
        assert [f["component_id"] for f in out["faults"]] == ["frame_sync-ch07-a"]
        assert c.post("/chaos/nope").status_code == 404
        assert c.post("/chaos/encoder", params={"channel": "CH-99"}).status_code == 422
        st = c.get("/status").json()
        assert st["media"] == "off" and len(st["faults"]) == 1
        fixed = c.post("/pods/restart", params={"channel": "CH-07", "system": "frame_sync"}).json()
        assert fixed["cleared_faults"] == ["lipsync_drift"]
        assert c.post("/faults/source_feed_loss", params={"channel": "CH-04"}).status_code == 200
        assert len(c.delete("/faults").json()["cleared"]) == 1
        mv = c.get("/multiviewer").json()
        assert len(mv["sources"]) == 14 and {lo["id"] for lo in mv["layouts"]} == {"main-4x4", "onair-3x3"}
        assert c.post("/control/changeover", params={"channel": "CH-04", "side": "B"}).json()["changed"]
        assert c.post("/control/changeover", params={"channel": "CH-04", "side": "A"}).json()["changed"]
        assert "Break it" in c.get("/chaos").text
        with c.websocket_connect("/multiviewer/stream") as ws:
            assert len(ws.receive_json()["sources"]) == 14


class _Pipe:
    def __init__(self) -> None:
        self.data = b""

    def write(self, b: bytes) -> None:
        self.data += b


class _Proc:
    returncode = None

    def __init__(self) -> None:
        self.stdin = _Pipe()


def test_impairments_become_ffmpeg_filter_commands(tmp_path: Path):
    r = FfmpegRenderer("CH-04-A", tmp_path / "p.ffconcat", tmp_path / "out", lambda: 0.0)
    r.proc = _Proc()  # type: ignore[assignment]
    r.apply(Impairments(black=True, silent=True))
    sent = r.proc.stdin.data.decode()  # type: ignore[union-attr]
    assert "clutyuv@black -1 y 16\n" in sent and "clutyuv@black -1 u 128\n" in sent
    assert "cvolume@gain -1 volume 0.000\n" in sent

    r.proc.stdin.data = b""  # type: ignore[union-attr]
    r.apply(Impairments(audio_delay_ms=120.0, pixelate=8))
    sent = r.proc.stdin.data.decode()  # type: ignore[union-attr]
    assert (
        "cadelay@sync -1 delays 120\n" in sent and "cscale@pix -1 w 53\n" in sent and "clutyuv@black -1 y val\n" in sent
    )

    r.proc.stdin.data = b""  # type: ignore[union-attr]
    r.apply(Impairments(audio_delay_ms=122.0, pixelate=8))  # under 5 ms: not worth a command
    assert r.proc.stdin.data == b""  # type: ignore[union-attr]
    r.apply(CLEAN)
    assert "cadelay@sync -1 delays 0" in r.proc.stdin.data.decode()  # type: ignore[union-attr]


def test_measurements_are_read_from_ffmpeg_metadata(tmp_path: Path):
    r = FfmpegRenderer("CH-04-A", tmp_path / "p.ffconcat", tmp_path / "out", lambda: 0.0)
    assert r.measurement() is None
    for k, v in [
        ("lavfi.signalstats.YAVG", "16"),
        ("lavfi.r128.S", "-27.5"),
        ("lavfi.astats.1.Peak_level", "-inf"),
        ("lavfi.astats.2.Peak_level", "-12.0"),
        ("lavfi.freezedetect.freeze_start", "12.5"),
    ]:
        r._read(k, v)
    m = r.measurement()
    assert m is not None
    assert (m.yavg, m.loudness_s, m.peak_l, m.peak_r, m.frozen) == (16.0, -27.5, -120.0, -12.0, True)
    r._read("lavfi.freezedetect.freeze_end", "20.0")
    assert r.measurement().frozen is False  # type: ignore[union-attr]


def test_the_ffmpeg_command_streams_hls_and_starts_at_the_feed_position(tmp_path: Path):
    r = FfmpegRenderer("CH-04-A", tmp_path / "p.ffconcat", tmp_path / "out", lambda: 93.5)
    cmd = r.command(93.5)
    assert cmd[cmd.index("-ss") + 1] == "93.50" and cmd[cmd.index("-f", cmd.index("-c:a")) + 1] == "hls"
    assert cmd[-1].endswith("out/index.m3u8")
