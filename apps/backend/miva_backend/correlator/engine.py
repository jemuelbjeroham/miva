"""T1: correlation and fault localisation (no model). For an incident's signal: read the latest line per system on
the channel's paths, compute the facts the rules talk about, apply policies/correlation_rules.yaml, and build a
`Situation` from the topology (suspect, upstream chain, blast radius, redundancy, recent changes, maintenance).
Also keeps alarm EPISODES (one per rule / channel / side while it repeats) and writes them to the graph.

Log text is UNTRUSTED: only structured fields (level, attrs) and fixed message checks decide facts; nothing in a
message can pick a rule or a suspect.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from miva_contracts import FaultDomain, LogEvent, Side, Signal
from miva_contracts.incident import Change, Situation
from miva_observability import get_logger

from ..graphstore.alarms import AlarmEpisode, AlarmRepo
from ..ingest.window import EventWindow
from .rules import CorrelationRules
from .topology import TopologyCache

log = get_logger(__name__)
CHAIN_SYSTEMS = ("playout", "frame_sync", "audio", "encoder")  # a path's own components after its source


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass
class Observation:
    """What one channel side looks like right now (built by code from the window)."""

    channel: str
    side: str
    chain: list[str] = field(default_factory=list)
    link_lost: bool = False
    link: str | None = None
    input_lost: bool = False
    input_silent: bool = False
    faulty: list[tuple[str, str]] = field(default_factory=list)  # (component id, why), upstream first
    symptoms: set[str] = field(default_factory=set)
    probe: str | None = None
    probe_seen: bool = False
    any_logs: bool = False
    refs: list[str] = field(default_factory=list)

    def facts(self) -> dict[str, bool]:
        input_ok = not (self.link_lost or self.input_lost or self.input_silent)
        return {
            "link_lost": self.link_lost, "input_lost": self.input_lost, "input_silent": self.input_silent,
            "input_ok": input_ok, "component_fault": bool(self.faulty), "chain_healthy": not self.faulty,
            "output_alarm": bool(self.symptoms), "probe_offline": self.any_logs and not self.probe_seen,
        }  # fmt: skip

    @property
    def healthy(self) -> bool:
        f = self.facts()
        return f["input_ok"] and f["chain_healthy"] and not f["output_alarm"] and not f["probe_offline"]


def _ref(e: LogEvent) -> str:
    side = f"/{e.side.value}" if e.side else ""
    return f"log:{e.system}{side}@{e.ts:%H:%M:%S} {e.level} {e.message[:60]}"


def _component_fault(system: str, e: LogEvent) -> str | None:
    a = e.attrs
    if system == "playout" and (a.get("status") == "down" or a.get("ready") is False):
        return "not running (crashed)"
    if system == "playout" and (
        e.level != "INFO" or a.get("output") == "black" or (a.get("duration_delta_s") or 0) > 0
    ):
        return "output black" if a.get("output") == "black" else "asset problem"
    if system == "frame_sync" and (a.get("ref_locked") is False or e.level != "INFO"):
        return "lost its reference"
    if system == "audio" and (a.get("muted") is True or e.level != "INFO"):
        return "programme output muted"
    if system == "encoder" and (e.level != "INFO" or (a.get("cc_errors") or 0) > 0):
        return "continuity errors"
    return None


class Correlator:
    def __init__(
        self,
        rules: CorrelationRules,
        window: EventWindow,
        alarms: AlarmRepo | None = None,
        *,
        clock: Callable[[], datetime] = _now,
        observe_s: float = 30.0,
        episode_gap_s: float = 600.0,
    ) -> None:
        self.rules, self.window, self.alarms, self.clock = rules, window, alarms, clock
        self.observe_s, self.episode_gap = observe_s, timedelta(seconds=episode_gap_s)
        self.topology = TopologyCache.empty()
        self.episodes: dict[tuple[str, str | None, str | None], AlarmEpisode] = {}

    def set_topology(self, cache: TopologyCache) -> None:
        self.topology = cache
        log.info("correlator topology updated", extra={"version": cache.version, "nodes": len(cache.nodes)})

    # ------------------------------------------------------------------ observing
    def _latest(self, channel: str) -> dict[tuple[str, str | None], LogEvent]:
        out: dict[tuple[str, str | None], LogEvent] = {}
        for e in self.window.events(channel, since_s=self.observe_s):
            out[(e.system, e.side.value if e.side else None)] = e  # oldest first: the last one wins
        return out

    def observe(self, channel: str, side: str) -> Observation:
        topo, th = self.topology, self.rules.symptom_thresholds
        chain = topo.chain(channel, side)
        ob = Observation(channel=channel, side=side, chain=chain, probe=topo.probe(channel, side))
        latest = self._latest(channel)
        mine = {sysname: e for (sysname, s), e in latest.items() if s == side}
        ob.any_logs = bool(mine)
        for comp in chain:  # shared contribution links: their own logs, under the contribution tile's id
            if topo.type_of(comp) == "link":
                tile = topo.contribution_source(comp)
                link_ev = next((e for (sy, _), e in self._latest(tile).items() if sy == "link"), None) if tile else None
                if link_ev is not None and (link_ev.attrs.get("signal") == "lost" or link_ev.level == "ERROR"):
                    ob.link_lost, ob.link = True, comp
                    ob.refs.append(_ref(link_ev))
        src = mine.get("source")
        if src is not None:
            ob.input_lost = src.attrs.get("signal") == "lost"
            ob.input_silent = not ob.input_lost and (src.attrs.get("audio_dbfs") or 0) <= -60
            if ob.input_lost or ob.input_silent:
                ob.refs.append(_ref(src))
        own = {topo.type_of(c): c for c in topo.own_chain(channel, side)}
        for system in CHAIN_SYSTEMS:
            comp = own.get(system) or f"{system}-{channel.lower().replace('-', '')}-{side.lower()}"
            e = mine.get(system)
            if e is None:
                if ob.any_logs and system == "encoder":
                    ob.faulty.append((comp, "not reporting (crashed or stopped)"))
                continue
            why = _component_fault(system, e)
            if why:
                ob.faulty.append((comp, why))
                ob.refs.append(_ref(e))
        probe = mine.get("probe")
        if probe is not None:
            ob.probe_seen = True
            a = probe.attrs
            ob.symptoms |= {s for s, on in (("black", a.get("black")), ("freeze", a.get("frozen")),
                                            ("silence", a.get("silence"))) if on}  # fmt: skip
            if probe.message == "no signal":
                ob.symptoms.add("no_signal")
            if a.get("lipsync_ms") is not None and abs(float(a["lipsync_ms"])) >= th.lipsync_ms:
                ob.symptoms.add("lipsync")
            if (a.get("cc_errors") or 0) >= th.cc_errors:
                ob.symptoms.add("macroblocking")
            if a.get("loudness_lufs") is not None and float(a["loudness_lufs"]) >= th.loudness_lufs:
                ob.symptoms.add("loudness")
            if ob.symptoms:
                ob.refs.append(_ref(probe))
        return ob

    # ------------------------------------------------------------------ localising
    def _suspect(self, kind: str, ob: Observation) -> str | None:
        if kind == "link":
            return ob.link
        if kind == "source":
            return next((c for c in ob.chain if self.topology.type_of(c) == "source"), None)
        if kind == "first_faulty_component":
            return ob.faulty[0][0] if ob.faulty else None
        if kind == "probe":
            return ob.probe
        return ob.chain[-1] if ob.chain else None

    async def situate(self, signal: Signal, incident_id: str | None = None, *, record: bool = True) -> Situation:
        """`record=False`: look only (the duplicate check, the watcher): no alarm episode is written or counted."""
        t0 = time.perf_counter()
        ch = signal.channel
        if not ch or not self.topology.sides(ch):
            sit = Situation(status="inconclusive", channel=ch, side=signal.side,
                            reasons=["the channel is not in the topology (or none was loaded)"],
                            topology_version=self.topology.version)  # fmt: skip
            await self._episode(signal, incident_id, sit) if record else None
            return sit
        sides = [signal.side.value] if signal.side else self.topology.sides(ch)
        obs = [self.observe(ch, s) for s in sides]
        ranked = []
        for ob in obs:
            matched = [r for r in self.rules.rules if r.holds(ob.facts(), ob.symptoms)]
            if matched:
                ranked.append((matched[0].then.confidence, ob, matched))
        if not ranked:
            ob = obs[0]
            sit = Situation(
                status="inconclusive", channel=ch, side=Side(ob.side), symptoms=sorted(ob.symptoms),
                reasons=["no correlation rule matched what the channel's components and probe report"],
                evidence_refs=ob.refs[:20], topology_version=self.topology.version,
            )  # fmt: skip
            await self._episode(signal, incident_id, sit) if record else None
            return sit
        _, ob, matched = max(ranked, key=lambda x: x[0])
        best = matched[0]
        conf = best.then.confidence
        margin = self.rules.conflict_margin
        rivals = [r for r in matched[1:] if r.then.fault_domain != best.then.fault_domain
                  and r.then.confidence >= conf - margin]  # fmt: skip
        reasons = [f"rule {best.id}: {', '.join(f'{k}={v}' for k, v in best.when.items())}"]
        if rivals:
            conf -= margin
            reasons.append(f"conflicts with {', '.join(r.id for r in rivals)}: confidence lowered")
        suspect = self._suspect(best.then.suspect, ob)
        upstream = self.topology.upstream(suspect, hops=6) if suspect else []
        changes = await self._changes([x for x in [suspect, *upstream] if x])
        maintenance = [c for c in changes if c.type == "maintenance" and c.at <= self.clock() <= (c.until or c.at)]
        recent = [c for c in changes if c.type != "maintenance"]
        if recent:
            conf = min(1.0, conf + self.rules.change_boost)
            reasons.append(f"recent change upstream: {recent[-1].id} ({recent[-1].type} on {recent[-1].component})")
        for comp, why in ob.faulty[:3]:
            reasons.append(f"{comp}: {why}")
        if ob.symptoms:
            reasons.append(f"output probe shows {', '.join(sorted(ob.symptoms))}")
        other = [o for o in (self.observe(ch, s) for s in self.topology.sides(ch)) if o.side != ob.side]
        if ob.link_lost or not other:
            redundancy = "backup_degraded" if ob.link_lost and other else "no_backup"
        else:
            redundancy = "backup_healthy" if all(o.healthy for o in other) else "backup_degraded"
        affected = self.topology.downstream_channels(suspect) if suspect and best.then.suspect != "probe" else [ch]
        sit = Situation(
            status="suppressed" if maintenance else "localised",
            channel=ch, side=Side(ob.side), suspected_component=suspect,
            component_type=self.topology.type_of(suspect) if suspect else None,
            fault_domain=FaultDomain(best.then.fault_domain), confidence=round(max(0.0, conf), 3),
            confident=conf >= self.rules.confident_at and not maintenance,
            symptoms=sorted(ob.symptoms), upstream=upstream[:6], affected_channels=affected or [ch],
            affected_paths=self.topology.downstream_paths(suspect) if suspect else [],
            redundancy=redundancy,  # type: ignore[arg-type]
            recent_changes=[f"{c.id} {c.type} on {c.component}: {c.description[:120]}" for c in changes][:6],
            matched_rule_ids=[r.id for r in matched], conflict=bool(rivals),
            reasons=([f"maintenance window {maintenance[0].id} covers {maintenance[0].component}: suppressed"]
                     if maintenance else []) + reasons,
            evidence_refs=ob.refs[:20], topology_version=self.topology.version,
        )  # fmt: skip
        await self._episode(signal, incident_id, sit) if record else None
        log.info(
            "situation",
            extra={"incident_id": incident_id, "status": sit.status, "suspect": suspect, "domain": sit.fault_domain,
                   "confidence": sit.confidence, "confident": sit.confident, "rules": sit.matched_rule_ids,
                   "affected": sit.affected_channels, "redundancy": redundancy, "ms": _ms(t0)},
        )  # fmt: skip
        return sit

    async def _changes(self, components: list[str]) -> list[Change]:
        if self.alarms is None or not components:
            return []
        since = self.clock() - timedelta(hours=self.rules.change_lookback_h)
        try:
            return await self.alarms.changes_on(components, since)
        except Exception:  # noqa: BLE001 - no change correlation is better than no situation
            log.warning("change lookup failed", exc_info=True)
            return []

    # ------------------------------------------------------------------ alarm episodes
    async def _episode(self, signal: Signal, incident_id: str | None, sit: Situation) -> None:
        now = self.clock()
        side = signal.side.value if signal.side else (sit.side.value if sit.side else None)
        key = (signal.detector, signal.channel, side)
        ep = self.episodes.get(key)
        if ep is None or ep.cleared_at is not None or now - ep.last_at > self.episode_gap:
            ep = AlarmEpisode(
                id=f"ALM-{signal.detector}-{signal.channel or 'estate'}-{side or 'x'}-{now:%Y%m%d%H%M%S}",
                rule_id=signal.detector, channel=signal.channel, side=side, started_at=now, last_at=now,
            )  # fmt: skip
            self.episodes[key] = ep
        else:
            ep.count += 1
            ep.last_at = now
        ep.incident_id = incident_id or ep.incident_id
        ep.symptoms = sorted(set(ep.symptoms) | set(sit.symptoms))
        ep.probe = self.topology.probe(signal.channel, side) if signal.channel and side else None
        if ep.id not in sit.alarm_ids:
            sit.alarm_ids.append(ep.id)
        if self.alarms is not None:
            try:
                await self.alarms.write_episode(ep)
            except Exception:  # noqa: BLE001
                log.warning("alarm episode not written to the graph", exc_info=True)

    async def clear(self, incident_id: str) -> None:
        now = self.clock()
        for ep in self.episodes.values():
            if ep.incident_id == incident_id and ep.cleared_at is None:
                ep.cleared_at = now
        if self.alarms is not None:
            try:
                await self.alarms.clear_incident(incident_id, now)
            except Exception:  # noqa: BLE001
                log.warning("alarm episodes not cleared in the graph", exc_info=True)

    async def record_change(self, change: Change) -> None:
        if self.alarms is None:
            raise RuntimeError("no change store configured")
        await self.alarms.record_change(change)


def _ms(t0: float) -> int:
    return round((time.perf_counter() - t0) * 1000)
