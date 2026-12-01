"""Build the simulator's video library from `media/manifest.yaml` (`make sim-media`).

    manifest.yaml ──▶ download the Commons low-res transcode ──▶ media/.cache/<id>/source.webm (sha256 checked)
                  ──▶ ffmpeg: cut each segment, 426x240 H.264 + AAC, loudness to -23 LUFS ──▶ media/library/<asset>.mp4
                  ──▶ ffmpeg lavfi: bars + tone, test card, ads ──────────────────────────▶ media/library/<asset>.mp4
                  ──▶ media/library/library.json (assets, durations) + media/CREDITS.md (committed)

Downloads are untrusted data: each sits in its own folder and is only ever read by ffmpeg, never executed.
`--pin` records the SHA-256 of a first download in the manifest; after that a mismatch stops the build.
Run: uv run --package miva-simulator python -m miva_simulator.media_fetch [--pin] [--only id,id] [--contact]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import yaml

MEDIA = Path(__file__).resolve().parent.parent / "media"
MANIFEST = MEDIA / "manifest.yaml"
CACHE = MEDIA / ".cache"
LIBRARY = MEDIA / "library"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def download(clip: dict, agent: str) -> Path:
    folder = CACHE / clip["id"]
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / "source.webm"
    if dest.exists() and (not clip.get("sha256") or sha256(dest) == clip["sha256"]):
        return dest
    part = dest.with_suffix(".part")
    print(f"  downloading {clip['id']}", flush=True)
    for attempt in range(6):  # be polite to Wikimedia: honour Retry-After, back off on 429 / 5xx
        with httpx.stream("GET", clip["url"], headers={"User-Agent": agent}, follow_redirects=True, timeout=120) as r:
            if r.status_code == 429 or r.status_code >= 500:
                wait = max(float(r.headers.get("retry-after") or 0), 30 * 2**attempt)
                print(f"  {clip['id']}: HTTP {r.status_code}, retrying in {wait:.0f} s", flush=True)
                time.sleep(min(wait, 300))
                continue
            r.raise_for_status()
            with part.open("wb") as f:
                for chunk in r.iter_bytes(1 << 20):
                    f.write(chunk)
            break
    else:
        raise SystemExit(f"{clip['id']}: still rate-limited after 6 tries; run again later")
    part.replace(dest)
    time.sleep(20)  # space out downloads
    want = clip.get("sha256")
    if want and sha256(dest) != want:
        dest.unlink()
        raise SystemExit(f"{clip['id']}: checksum mismatch: the file changed upstream; check it and re-pin")
    return dest


def ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


def probe_duration(path: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        check=True,
        capture_output=True,
        text=True,
    )
    return round(float(out.stdout.strip()), 2)


def _video_out(o: dict) -> list[str]:
    w, h, fps = o["width"], o["height"], o["fps"]
    vf = f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,fps={fps},format=yuv420p"
    kbps = o["video_kbps"]
    return [
        "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-profile:v", "main",
        "-b:v", f"{kbps}k", "-maxrate", f"{int(kbps * 1.2)}k", "-bufsize", f"{kbps * 2}k",
        "-g", str(fps * 2), "-keyint_min", str(fps * 2), "-sc_threshold", "0",
    ]  # fmt: skip


def _audio_out(o: dict, lufs: float) -> list[str]:
    return [
        "-af", f"loudnorm=I={lufs}:TP=-1:LRA=11,aresample=48000",
        "-c:a", "aac", "-b:a", f"{o['audio_kbps']}k", "-ac", "2",
        "-movflags", "+faststart",
    ]  # fmt: skip


def cut(src: Path, seg: dict, o: dict, dest: Path) -> None:
    ffmpeg(
        "-ss", str(seg["start_s"]), "-to", str(seg["end_s"]), "-i", str(src),
        *_video_out(o), *_audio_out(o, o["loudness_lufs"]), str(dest),
    )  # fmt: skip


def generate(item: dict, o: dict, dest: Path) -> None:
    d = str(item["duration_s"])
    size = f"{o['width']}x{o['height']}"
    kind = item["kind"]
    if kind == "bars_tone":  # line-up tone is a fixed level, not loudness-normalised
        ffmpeg(
            "-f", "lavfi", "-i", f"smptehdbars=size={size}:rate={o['fps']}:duration={d}",
            "-f", "lavfi", "-i", f"sine=frequency=1000:sample_rate=48000:duration={d}",
            *_video_out(o), "-af", "aresample=48000",  # lavfi sine is 1/8 full scale = -18 dBFS: EBU line-up
            "-c:a", "aac", "-b:a", f"{o['audio_kbps']}k", "-ac", "2", "-movflags", "+faststart", str(dest),
        )  # fmt: skip
    elif kind == "testcard":
        ffmpeg(
            "-f", "lavfi", "-i", f"testsrc2=size={size}:rate={o['fps']}:duration={d}",
            "-f", "lavfi", "-i", f"anoisesrc=color=pink:amplitude=0.05:sample_rate=48000:duration={d}",
            *_video_out(o), *_audio_out(o, -30), str(dest),
        )  # fmt: skip
    elif kind == "ad":
        chord = "+".join(f"sin(2*PI*{f}*t)" for f in (261.6, 329.6, 392.0))
        ffmpeg(
            "-f", "lavfi", "-i", f"gradients=size={size}:rate={o['fps']}:duration={d}:speed=0.02",
            "-f", "lavfi", "-i", f"aevalsrc=0.2*({chord})*(0.6+0.4*sin(2*PI*2*t)):s=48000:d={d}",
            *_video_out(o), *_audio_out(o, item["loudness_lufs"]), str(dest),
        )  # fmt: skip
    else:
        raise SystemExit(f"unknown generated kind {kind}")


def contact_sheet(src: Path, dest: Path, every_s: int = 20) -> None:
    """One frame every `every_s` seconds, tiled: to pick segments by eye (scratch use, not part of the library)."""
    n = max(1, int(probe_duration(src) // every_s) + 1)
    cols = 8
    rows = (n + cols - 1) // cols
    ffmpeg(
        "-i", str(src), "-vf", f"fps=1/{every_s},scale=213:-2,tile={cols}x{rows}:padding=2",
        "-frames:v", "1", str(dest),
    )  # fmt: skip


def credits(m: dict) -> str:
    lines = [
        "# Credits: simulator video library",
        "",
        "Generated by `make sim-media` from `media/manifest.yaml`. The clips are not in git; this file is.",
        "Every clip below was cut into segments and transcoded (426x240 H.264 + AAC, loudness-normalised).",
        "MIVA and this simulator are not endorsed by any of the authors below, NASA included.",
        "",
        "| Title | Author | Licence | Source | Changes |",
        "|---|---|---|---|---|",
    ]
    for c in m["clips"]:
        page = "https://commons.wikimedia.org/wiki/" + c["commons"].replace(" ", "_")
        lines.append(
            f"| {c['title']} | {c['author']} | [{c['licence']}]({c['licence_url']}) | [Wikimedia Commons]({page}) "
            "| cut, transcoded |"
        )
    lines += ["", "Test signals (bars and tone, test card, ads) are generated with ffmpeg and carry no licence.", ""]
    return "\n".join(lines)


def pin(clip_id: str, digest: str) -> None:
    """Write the sha256 into the manifest in place (keeps comments and order)."""
    text = MANIFEST.read_text()
    block = re.compile(rf"(- id: {re.escape(clip_id)}\n(?:(?!  - id: ).*\n)*?\s+sha256: )null")
    new, n = block.subn(rf"\g<1>{digest}", text, count=1)
    if n:
        MANIFEST.write_text(new)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pin", action="store_true", help="record the sha256 of first downloads in the manifest")
    ap.add_argument("--only", default="", help="comma-separated clip / generated ids")
    ap.add_argument("--contact", type=Path, help="write contact sheets of the sources into this folder and stop")
    args = ap.parse_args(argv)
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        print("ffmpeg and ffprobe are needed: brew install ffmpeg", file=sys.stderr)
        return 2
    m: dict[str, Any] = yaml.safe_load(MANIFEST.read_text())
    only = {s for s in args.only.split(",") if s}
    o = m["output"]
    LIBRARY.mkdir(parents=True, exist_ok=True)
    assets: list[dict] = []

    for clip in m["clips"]:
        if only and clip["id"] not in only:
            continue
        src = download(clip, m["user_agent"])
        if not clip.get("sha256"):
            digest = sha256(src)
            print(f"  {clip['id']}: sha256 {digest} ({'pinned' if args.pin else 'not pinned: use --pin'})")
            if args.pin:
                pin(clip["id"], digest)
        if args.contact:
            args.contact.mkdir(parents=True, exist_ok=True)
            contact_sheet(src, args.contact / f"{clip['id']}.jpg")
            continue
        for i, seg in enumerate(clip.get("segments") or [], 1):
            asset = f"{clip['id']}_{i:02d}"
            dest = LIBRARY / f"{asset}.mp4"
            if not dest.exists():
                print(f"  cutting {asset}", flush=True)
                cut(src, seg, o, dest)
            assets.append(
                {
                    "id": asset,
                    "clip": clip["id"],
                    "title": clip["title"],
                    "genre": clip["genre"],
                    "label": seg.get("label", ""),
                    "duration_s": probe_duration(dest),
                    "file": dest.name,
                }
            )
    if args.contact:
        return 0
    for item in m.get("generated") or []:
        if only and item["id"] not in only:
            continue
        dest = LIBRARY / f"{item['id']}.mp4"
        if not dest.exists():
            print(f"  generating {item['id']}", flush=True)
            generate(item, o, dest)
        assets.append(
            {"id": item["id"], "clip": None, "title": item["id"], "genre": item["kind"], "label": "",
             "duration_s": probe_duration(dest), "file": dest.name}
        )  # fmt: skip

    if not only:
        (LIBRARY / "library.json").write_text(json.dumps({"assets": assets}, indent=2) + "\n")
        (MEDIA / "CREDITS.md").write_text(credits(m))
    print(f"library: {len(assets)} assets in {LIBRARY}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
