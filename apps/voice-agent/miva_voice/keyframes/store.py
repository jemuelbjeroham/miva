"""Keyframe store on the bot host: JPEG + JSON sidecar per keyframe. Raw frames never leave this machine;
`load_for_export` returns a redacted copy. Old frames are purged after `retention_hours`."""

from __future__ import annotations

import asyncio
import io
import json
from datetime import datetime, timedelta
from pathlib import Path

from miva_contracts import KeyframeRef
from PIL import Image

from .frames import Frame
from .redactor import Redactor


class KeyframeStore:
    def __init__(self, root: Path, session_id: str, *, jpeg_quality: int = 80, retention_hours: int = 24) -> None:
        self.dir = Path(root) / session_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.session_id, self.quality = session_id, jpeg_quality
        self.retention = timedelta(hours=retention_hours)
        self._refs: list[KeyframeRef] = []

    def save(self, frame: Frame, phash: str, incident_id: str | None = None) -> KeyframeRef:
        ref = KeyframeRef(
            ts=frame.ts,
            session_id=self.session_id,
            incident_id=incident_id,
            phash=phash,
            presenter=frame.presenter,
            width=frame.image.width,
            height=frame.image.height,
            path="",
        )
        path = self.dir / f"{frame.ts:%Y%m%dT%H%M%S%f}_{ref.id}.jpg"
        frame.image.save(path, "JPEG", quality=self.quality)
        ref.path = str(path)
        path.with_suffix(".json").write_text(ref.model_dump_json())
        self._refs.append(ref)
        return ref

    def latest(self, n: int) -> list[KeyframeRef]:
        return self._refs[-n:] if n > 0 else []

    def nearest(self, ts: datetime) -> KeyframeRef | None:
        """Keyframe on screen at `ts`: the last one saved at or before it (else the first after)."""
        before = [r for r in self._refs if r.ts <= ts]
        if before:
            return before[-1]
        return self._refs[0] if self._refs else None

    def tag(self, ref_id: str) -> None:
        for r in self._refs:
            if r.id == ref_id and not r.tagged:
                r.tagged = True
                Path(r.path).with_suffix(".json").write_text(r.model_dump_json())

    async def load_for_export(self, ref: KeyframeRef, redactor: Redactor) -> bytes:
        """Redacted JPEG for a frame leaving the host. Decode/encode run off the event loop."""
        img = await asyncio.to_thread(lambda: Image.open(ref.path).convert("RGB"))
        img = await redactor.redact(img)
        return await asyncio.to_thread(self._encode, img)

    def _encode(self, img: Image.Image) -> bytes:
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=self.quality)
        return buf.getvalue()

    def purge(self, now: datetime) -> int:
        cutoff, removed = now - self.retention, 0
        for meta in self.dir.parent.glob("*/*.json"):
            try:
                ts = datetime.fromisoformat(json.loads(meta.read_text())["ts"])
            except (ValueError, KeyError, json.JSONDecodeError):
                continue
            if ts < cutoff:
                meta.with_suffix(".jpg").unlink(missing_ok=True)
                meta.unlink(missing_ok=True)
                removed += 1
        self._refs = [r for r in self._refs if r.ts >= cutoff]
        return removed
