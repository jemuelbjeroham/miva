"""Context engine: the live picture of the estate, kept ready for the user-facing agents at all times, and the
per-reply selection of what each one needs (POST /context/pack).

    refresh loop (every context.refresh_s) ──▶ LivePicture: the SRE snapshot (incidents, approvals, bridges,
                                               channels, KPIs, trend, activity) + MIVA's triage notices
    pack(request) ──▶ profile for the audience (policies/context_profiles.yaml)
                      always sections + the widgets on the person's screen + words in their message
                      + detail for incidents / channels they named or have open ("focus")
                      ──▶ ContextPack (within the profile's budget; the rest named in `available`)

Selection is code (substring and id matching), never a model, so the person's text can only pull in context their
audience is allowed anyway; it never chooses a tool. Section text is built from MIVA's state; incident and alarm
summaries inside it are UNTRUSTED and the voice agent fences the whole pack. Logs carry section names and sizes,
never what the person typed.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from miva_config.config import ContextSettings
from miva_contracts.console import SreSnapshot, TriageNotice
from miva_contracts.context import ContextPack, ContextRequest, ContextSection, InsertReason
from miva_observability import get_logger

from ..console.overview import RESOLVED, SreOverview
from ..state.brief import progress
from .profiles import ContextProfile

log = get_logger(__name__)

INCIDENT_ID = re.compile(r"\bINC-[A-Z0-9][A-Z0-9-]{0,40}\b", re.IGNORECASE)
CHANNEL_ID = re.compile(r"\bch(?:annel)?[\s-]?0*(\d{1,3})\b", re.IGNORECASE)
MAX_FOCUS = 4  # detail sections per kind in one pack
PRIORITY: dict[InsertReason, int] = {"always": 0, "focus": 1, "mentioned": 2, "on_screen": 3}


def channel_id(n: str) -> str:
    return f"CH-{int(n):02d}"


def named_incidents(text: str | None) -> list[str]:
    return list(dict.fromkeys(m.upper() for m in INCIDENT_ID.findall(text or "")))


def named_channels(text: str | None) -> list[str]:
    return list(dict.fromkeys(channel_id(n) for n in CHANNEL_ID.findall(text or "")))


@dataclass
class LivePicture:
    at: datetime
    snapshot: SreSnapshot
    notices: list[TriageNotice] = field(default_factory=list)


class ContextEngine:
    def __init__(
        self,
        overview: SreOverview,
        profiles: dict[str, ContextProfile],
        cfg: ContextSettings,
        *,
        store=None,  # StateStore: incident detail
        operator_context=None,  # OperatorContext: channel health + open incidents per channel
        notices=None,  # NoticeStore: MIVA's triage notices
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.overview, self.profiles, self.cfg = overview, profiles, cfg
        self.store, self.operator_context, self.notices, self.clock = store, operator_context, notices, clock
        self.live: LivePicture | None = None
        self._lock = asyncio.Lock()
        self._dirty = asyncio.Event()

    # ------------------------------------------------------------------ the live picture
    async def refresh(self) -> LivePicture:
        async with self._lock:
            snap = await self.overview.snapshot("24h")
            notices: list[TriageNotice] = []
            if self.notices is not None:
                with contextlib.suppress(Exception):
                    notices = await self.notices.recent(self.cfg.list_limit * 2)
            self.live = LivePicture(self.clock(), snap, notices)
            return self.live

    def invalidate(self) -> None:
        """Something changed (a console event): rebuild before the next interval."""
        self._dirty.set()

    async def run(self) -> None:
        """Keep the picture ready: rebuilt every `refresh_s`, or sooner after `invalidate()`."""
        while True:
            try:
                await self.refresh()
            except Exception:  # noqa: BLE001 - a failed refresh keeps the last picture; packs rebuild inline
                log.warning("context refresh failed", exc_info=True)
            self._dirty.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._dirty.wait(), self.cfg.refresh_s)

    async def picture(self) -> LivePicture:
        live = self.live
        if live is None or (self.clock() - live.at).total_seconds() > self.cfg.max_age_s:
            return await self.refresh()
        return live

    # ------------------------------------------------------------------ one reply's context
    async def pack(self, req: ContextRequest) -> ContextPack:
        profile = self.profiles.get(req.audience)
        live = await self.picture()
        if profile is None:  # deny by default
            return ContextPack(audience=req.audience, live_at=live.at)
        wanted: dict[str, InsertReason] = {}

        def want(name: str, reason: InsertReason) -> None:
            if profile.permits(name) and (name not in wanted or PRIORITY[reason] < PRIORITY[wanted[name]]):
                wanted[name] = reason

        for s in profile.always:
            want(s, "always")
        for widget in req.view.widgets:
            for s in profile.on_screen.get(widget.split(":", 1)[0], []):
                want(s, "on_screen")
        q = (req.query or "").lower()
        for s, words in profile.on_mention.items():
            if q and any(w in q for w in words):
                want(s, "mentioned")
        if "incident" in profile.focus:
            ids = [*([req.view.incident_id] if req.view.incident_id else []), *named_incidents(req.query)]
            for iid in list(dict.fromkeys(i.upper() for i in ids))[:MAX_FOCUS]:
                want(f"incident:{iid}", "focus")
        if "channel" in profile.focus:
            chans = [*named_channels(req.query), *(c.upper() for c in req.view.channels)]
            for ch in list(dict.fromkeys(chans))[:MAX_FOCUS]:
                want(f"channel:{ch}", "focus")

        sections: list[ContextSection] = []
        used, left_out = 0, []
        for name, reason in sorted(wanted.items(), key=lambda kv: PRIORITY[kv[1]]):
            sec = await self._section(name, reason, live)
            if sec is None:
                continue
            if used + len(sec.text) > profile.budget_chars and reason != "always":
                left_out.append(name)
                continue
            sections.append(sec)
            used += len(sec.text)
        base = {n.split(":", 1)[0] for n in wanted}
        available = sorted({s for s in profile.allowed if s not in base and s not in ("incident", "channel")}
                           | set(left_out))  # fmt: skip
        pack = ContextPack(audience=req.audience, live_at=live.at, sections=sections, available=available, chars=used)
        log.info(
            "context pack",
            extra={"audience": req.audience, "sections": [f"{s.name}:{s.reason}" for s in sections],
                   "left_out": left_out, "chars": used, "age_s": round((self.clock() - live.at).total_seconds(), 1)},
        )  # fmt: skip
        return pack

    # ------------------------------------------------------------------ sections (code-built text)
    async def _section(self, name: str, reason: InsertReason, live: LivePicture) -> ContextSection | None:
        kind, _, arg = name.partition(":")
        build = {
            "summary": self._summary,
            "incidents": self._incidents,
            "approvals": self._approvals,
            "bridges": self._bridges,
            "channels": self._channels,
            "kpis": self._kpis,
            "trend": self._trend,
            "activity": self._activity,
            "notices": self._notices,
        }
        if kind == "incident":
            got = await self._incident(arg)
        elif kind == "channel":
            got = await self._channel(arg)
        elif kind in build:
            got = build[kind](live)
        else:
            return None
        if got is None:
            return None
        title, text = got
        return ContextSection(name=name, reason=reason, title=title, text=text)

    def _open(self, live: LivePicture):
        return [r for r in live.snapshot.incidents if r.status not in RESOLVED]

    def _summary(self, live: LivePicture) -> tuple[str, str]:
        s = live.snapshot
        k = s.kpis
        down = [c.id for c in s.channels if c.state != "on_air"]
        open_notices = [n for n in live.notices if n.status == "open"]
        lines = [
            f"Open incidents: {k.open_incidents} (SEV1: {k.sev1_active}, opened in the last 6 h: "
            f"{k.open_incidents_delta}).",
            f"Actions waiting for approval: {k.pending_approvals}. Live bridges: {k.live_bridges}.",
            f"Channels: {len(s.channels)} watched, not on air cleanly: {', '.join(down) or 'none'}.",
            f"Kill switch: {'armed (actions enabled)' if s.kill_switch_armed else 'actions stopped or unknown'}.",
            f"MIVA notices waiting for a person: {len(open_notices)}.",
        ]
        return "At a glance (same numbers as the SRE dashboard)", "\n".join(lines)

    def _incidents(self, live: LivePicture) -> tuple[str, str]:
        rows = self._open(live)
        lim = self.cfg.list_limit
        if not rows:
            return "Open incidents", "None open."
        lines = [
            f"{r.id} | {r.severity} | {r.channel} | {r.status} | owner {r.owner} | opened {r.created_at:%H:%M} | "
            f"{r.summary[:160]}"
            for r in rows[:lim]
        ]
        if len(rows) > lim:
            lines.append(f"... and {len(rows) - lim} more.")
        return f"Open incidents ({len(rows)})", "\n".join(lines)

    def _approvals(self, live: LivePicture) -> tuple[str, str]:
        a = live.snapshot.approvals
        if not a:
            return "Actions waiting for approval", "None."
        lines = [
            f"{p.request.tool} on {p.request.incident_id} | risk {p.risk_tier} | "
            f"approvers {', '.join(p.approver_roles)} | expires {p.expires_at:%H:%M:%S} | {p.readback[:200]}"
            for p in a[: self.cfg.list_limit]
        ]
        return f"Actions waiting for approval ({len(a)})", "\n".join(lines)

    def _bridges(self, live: LivePicture) -> tuple[str, str]:
        b = live.snapshot.bridges
        if not b:
            return "Live bridges", "None."
        lines = [f"{x.incident_id} | {x.severity} | MIVA {x.miva_state} | {x.meet_url} | {x.title[:120]}" for x in b]
        return f"Live bridges ({len(b)})", "\n".join(lines)

    def _channels(self, live: LivePicture) -> tuple[str, str]:
        ch = live.snapshot.channels
        bad = [c for c in ch if c.state != "on_air"]
        lines = [f"{c.id} | {c.state} | {c.reason or ''}" for c in bad]
        lines.append(f"On air cleanly: {len(ch) - len(bad)} of {len(ch)}.")
        return "Channel health", "\n".join(lines)

    def _kpis(self, live: LivePicture) -> tuple[str, str]:
        k = live.snapshot.kpis
        return "KPIs (last 24 h)", json.dumps(k.model_dump(mode="json"))

    def _trend(self, live: LivePicture) -> tuple[str, str]:
        b = live.snapshot.opened_per_hour
        return "Incidents opened per hour (last 24 h)", ", ".join(f"{x.start:%H}h:{x.opened}" for x in b if x.opened) \
            or "None opened in the last 24 h."  # fmt: skip

    def _activity(self, live: LivePicture) -> tuple[str, str]:
        items = live.snapshot.activity[: self.cfg.list_limit]
        if not items:
            return "MIVA's recent activity", "Nothing recent."
        lines = [
            f"{i.ts:%H:%M:%S} | {i.agent} | {i.incident_id or '-'} | {i.outcome} | {i.summary[:160]}" for i in items
        ]
        return "MIVA's recent activity (newest first)", "\n".join(lines)

    def _notices(self, live: LivePicture) -> tuple[str, str]:
        ns = [n for n in live.notices if n.status == "open"][: self.cfg.list_limit]
        if not ns:
            return "MIVA notices", "None waiting."
        lines = []
        for n in ns:
            match = f" | closest {n.match.incident_id}" if n.match else ""
            dflt = f" | default '{n.default_action}' at {n.default_at:%H:%M:%S}" if n.default_at else ""
            lines.append(f"{n.id} | {n.kind} | {n.channel or '-'} | {n.incident_id or '-'}{match}{dflt} | "
                         f"{n.summary[:160]}")  # fmt: skip
        return f"MIVA notices waiting ({len(ns)})", "\n".join(lines)

    async def _incident(self, incident_id: str) -> tuple[str, str] | None:
        if self.store is None:
            return None
        s = await self.store.get(incident_id)
        if s is None:
            return f"Incident {incident_id}", "No such incident in MIVA's state."
        d = {
            "incident_id": s.incident_id,
            "status": s.status.value,
            "severity": s.severity.label if s.severity else None,
            "channel": s.channel,
            "summary": s.summary[:400],
            "opened_at": s.opened_at.isoformat(),
            "ticket": s.ticket.ticket_id if s.ticket else None,
            "bridge": s.bridge.meet_url if s.bridge and s.bridge.meet_url else None,
            "progress": progress(s),
        }
        ts = s.troubleshooting
        if ts is not None and ts.findings is not None:
            d["findings"] = list(ts.findings.findings)[:5]
            d["not_found"] = list(ts.findings.not_found)[:4]
        return f"Incident {incident_id}", json.dumps({k: v for k, v in d.items() if v not in (None, [])})

    async def _channel(self, channel: str) -> tuple[str, str] | None:
        if self.operator_context is None:
            return None
        ctx = await self.operator_context.voice_context([channel])
        if not ctx.channels:
            return None
        f = ctx.channels[0]
        d = {
            "open_incidents": [
                {
                    "id": i.incident_id,
                    "severity": i.severity,
                    "status": i.status,
                    "summary": i.summary[:200],
                    "ticket": i.ticket_id,
                    "bridge": i.bridge_url,
                    "progress": i.progress,
                }
                for i in f.open_incidents
            ],  # fmt: skip
            "health": f.health[:24],
        }
        return f"Channel {channel}", json.dumps(d)
