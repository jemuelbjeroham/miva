"""Wire models of the simulated broadcast estate (sim/broadcast-simulator): faults, chaos scenarios, components,
changeover, topology and the multiviewer feed.

Used by the simulator's HTTP / WS API, the chaos CLI, the backend's multiviewer adapter and the MCP server's
estate adapter. The estate is SIMULATED: no real vendor, station or host names.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from .console import SourceState, WallLayout

Side = Literal["A", "B"]

# Component types in a channel path, in signal order, plus the shared contribution receiver.
# `system` is what logs, health samples and the pod tools call them.
System = Literal["source", "playout", "frame_sync", "audio", "encoder", "probe", "link"]

FaultKind = Literal[
    # demo chaos (one per area)
    "encoder_degraded",  # encoder: bitrate collapse, continuity errors, blocky picture
    "encoder_crash",  # encoder: process gone, no signal at the output
    "playout_black",  # playout: clip missing on the server, output goes to black + silence
    "lipsync_drift",  # frame sync: audio drifts late (params: target_ms, ramp_s)
    "audio_mute",  # audio processor: programme audio muted, picture fine
    "probe_false_freeze",  # monitoring: the probe reports a frozen picture that is not frozen
    "playout_crash",  # playout: the playout pod's engine dies (pod not ready): no signal on that path
    # the earlier catalogue (scenario evals and detector rules use them)
    "asset_truncated",  # playout: the next clip's copy on this side is shorter than its slot
    "asset_corrupt",  # playout: the next clip is corrupt on both sides
    "source_feed_loss",  # source: the path's input signal is lost
    "source_silence",  # source: the input has no audio
    "probe_false_black",  # monitoring: the probe reports black that is not there
    "probe_offline",  # monitoring: the probe stopped reporting
    "link_loss",  # contribution link (shared): the feed is lost for every channel it feeds
    "loud_ad",  # playout: the ad break plays a commercial 9 LU above the house level
]


class _Wire(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FaultRequest(_Wire):
    kind: FaultKind
    channel: Annotated[str, Field(pattern=r"^(CH-\d{2}|LINK-\d|STU-\d)$")]
    side: Side | None = "A"  # None: both sides (or not sided, for a link)
    params: dict[str, float] = Field(default_factory=dict)
    note: Annotated[str, Field(max_length=200)] = ""


class Fault(_Wire):
    id: str
    kind: FaultKind
    component_id: str
    system: System
    channel: str
    side: Side | None
    params: dict[str, float] = Field(default_factory=dict)
    started_at: datetime
    note: str = ""


class ChaosScenario(_Wire):
    """One ready-made way to break the estate (`make chaos-<name>`)."""

    name: str
    title: str
    area: Literal["encoder", "playout", "monitoring", "lipsync", "audio", "source", "link"]
    description: str
    kind: FaultKind
    channel: str  # default target
    side: Side | None = "A"
    params: dict[str, float] = Field(default_factory=dict)
    fix: str  # what an engineer does to fix it (for the demo script; MIVA is never told this)


class ChaosResult(_Wire):
    scenario: str
    faults: list[Fault]


class ComponentStatus(_Wire):
    """A component as the pod tools see it (simulated pods)."""

    pod: str  # component id, e.g. "encoder-ch04-a"
    channel: str | None
    system: System
    side: Side | None
    on_air: bool
    status: Literal["running", "degraded", "down"]
    restarts: int = 0
    faults: list[FaultKind] = Field(default_factory=list)


class RestartResult(_Wire):
    channel: str
    system: System
    side: Side | None
    restarted: bool
    cleared_faults: list[FaultKind]


class ChangeoverResult(_Wire):
    channel: str
    on_air: Side
    changed: bool


class TopologyNode(_Wire):
    id: str
    label: Literal["Channel", "Path", "Component", "Probe", "Source"]
    type: str  # channel | path | <system> | probe | contribution | studio
    name: str
    channel: str | None = None
    side: Side | None = None


class TopologyEdge(_Wire):
    src: str
    dst: str
    rel: Literal["HAS_PATH", "INCLUDES", "FEEDS", "MONITORS"]
    order: int | None = None


class Topology(_Wire):
    """GET /inventory/topology: what the estate is made of (the CMDB stand-in)."""

    version: str
    generated_at: datetime
    nodes: list[TopologyNode]
    edges: list[TopologyEdge]


class MultiviewerSnapshot(_Wire):
    """GET /multiviewer: every source with its alarms and meters, plus the wall layouts."""

    generated_at: datetime
    multiviewer_id: str
    sources: list[SourceState]
    layouts: list[WallLayout]


class EstateStatus(_Wire):
    """GET /status: what the simulator is doing (for the chaos CLI and the demo)."""

    started_at: datetime
    media: Literal["live", "off"]  # live: ffmpeg renders real picture + sound per source
    renderers_running: int
    sources: int
    faults: list[Fault]
    on_air: dict[str, Side]  # channel -> side on air
