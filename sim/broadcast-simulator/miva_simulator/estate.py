"""The estate's shape: channels, their A/B paths of components, contribution sources, playlists and wall layouts.

Built once from `estate.yaml` plus the media library index (`media/library/library.json`, `make sim-media`).
Pure data: no clock, no faults (faults.py), no processes (renderer.py).

    Channel CH-04 ── path A: source → playout → frame_sync → audio → encoder   (probe on the encoder output)
                 └─ path B: the same, a hot standby playing the same playlist in sync
    LINK-1 (contribution) ──FEEDS──▶ the source of every path of a channel with `input: LINK-1`
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
ESTATE_YAML = HERE / "estate.yaml"
MEDIA = HERE.parent / "media"
LIBRARY_JSON = MEDIA / "library" / "library.json"

PATH_SYSTEMS = ("source", "playout", "frame_sync", "audio", "encoder")  # signal order
SIDES = ("A", "B")
DEFAULT_ASSET_S = 300.0  # when the library has not been built (media off): a nominal clip length


def slug(source_or_channel: str) -> str:
    """CH-04 -> ch04, LINK-1 -> link-1, STU-1 -> stu-1."""
    s = source_or_channel.lower()
    return s.replace("-", "") if s.startswith("ch-") else s


def component_id(system: str, channel: str, side: str | None) -> str:
    """encoder-ch04-a, probe-link-1, source-stu-1; a contribution link is just its own id (link-1)."""
    if system == "link":
        return slug(channel)
    return f"{system}-{slug(channel)}" + (f"-{side.lower()}" if side else "")


@dataclass(frozen=True)
class Component:
    id: str
    system: str  # source | playout | frame_sync | audio | encoder | probe | link
    channel: str  # CH-04, or the contribution id (LINK-1, STU-1)
    side: str | None
    name: str


@dataclass(frozen=True)
class Asset:
    id: str
    title: str
    duration_s: float
    file: Path | None  # None when the library is not built


@dataclass(frozen=True)
class Tile:
    """One multiviewer source: a channel path (CH-04-A) or a contribution / studio feed (LINK-1)."""

    id: str
    name: str
    role: str  # playout | backup | contribution | studio
    group: str
    channel: str | None
    side: str | None
    chain: tuple[str, ...]  # component ids that carry this picture, upstream first (shared link included)
    probe: str  # the probe's component id
    feed: str  # whose playlist it plays: the channel id, or the contribution id it takes as input


@dataclass
class Layout:
    id: str
    name: str
    columns: int
    rows: int
    cells: list[tuple[str, int, int, int, int]]  # source id, x, y, w, h


@dataclass
class Estate:
    version: str
    multiviewer_id: str
    channels: dict[str, str]  # id -> name
    inputs: dict[str, str]  # channel -> contribution id it takes as input
    components: dict[str, Component]
    tiles: dict[str, Tile]
    playlists: dict[str, list[Asset]]  # feed id -> items in play order (ads included)
    layouts: list[Layout]
    library_built: bool
    contributions: dict[str, str] = field(default_factory=dict)  # id -> role
    auto_changeover: frozenset[str] = frozenset()  # channels whose changeover unit switches on loss of signal

    def components_of(self, channel: str, system: str | None = None, side: str | None = None) -> list[Component]:
        return [
            c
            for c in self.components.values()
            if c.channel == channel and (system is None or c.system == system) and (side is None or c.side == side)
        ]

    def tiles_through(self, component: str) -> list[Tile]:
        """Every multiviewer source whose picture passes through `component` (its blast radius)."""
        return [t for t in self.tiles.values() if component in t.chain]

    def playlist_s(self, feed: str) -> float:
        return sum(a.duration_s for a in self.playlists[feed]) or DEFAULT_ASSET_S

    def now_playing(self, feed: str, position_s: float) -> tuple[Asset, float]:
        """The asset at `position_s` into the feed's loop, and how far into it."""
        items = self.playlists[feed]
        pos = position_s % self.playlist_s(feed)
        for a in items:
            if pos < a.duration_s:
                return a, pos
            pos -= a.duration_s
        return items[-1], 0.0


def _library(path: Path) -> dict[str, Asset]:
    if not path.exists():
        return {}
    data = json.loads(path.read_text())
    return {
        a["id"]: Asset(a["id"], a["title"], float(a["duration_s"]), path.parent / a["file"]) for a in data["assets"]
    }


def _asset(lib: dict[str, Asset], aid: str) -> Asset:
    return lib.get(aid) or Asset(aid, aid.replace("_", " "), DEFAULT_ASSET_S, None)


def _place(columns: int, rows: int, raw: list) -> list[tuple[str, int, int, int, int]]:
    """Flow cells into the grid left to right, top to bottom, skipping cells a bigger tile already covers."""
    taken: set[tuple[int, int]] = set()
    out = []
    for item in raw:
        sid, w, h = (item, 1, 1) if isinstance(item, str) else (item["id"], item.get("w", 1), item.get("h", 1))
        spot = next(
            (
                (x, y)
                for y in range(rows)
                for x in range(columns - w + 1)
                if all((x + i, y + j) not in taken for i in range(w) for j in range(h)) and y + h <= rows
            ),
            None,
        )
        if spot is None:
            raise ValueError(f"layout has no room for {sid}")
        x, y = spot
        taken |= {(x + i, y + j) for i in range(w) for j in range(h)}
        out.append((sid, x, y, w, h))
    return out


def load(config: Path = ESTATE_YAML, library: Path = LIBRARY_JSON) -> Estate:
    cfg = yaml.safe_load(config.read_text())
    lib = _library(library)
    ad = cfg.get("ad_break")
    components: dict[str, Component] = {}
    tiles: dict[str, Tile] = {}
    playlists: dict[str, list[Asset]] = {}
    inputs: dict[str, str] = {}
    contributions: dict[str, str] = {}

    for src in cfg.get("contribution", []):
        sid, role = src["id"], src.get("role", "contribution")
        system = "link" if role == "contribution" else "source"
        comp = Component(component_id(system, sid, None), system, sid, None, src["name"])
        probe = Component(component_id("probe", sid, None), "probe", sid, None, f"Probe {sid}")
        components[comp.id], components[probe.id] = comp, probe
        playlists[sid] = [_asset(lib, a) for a in src["playlist"]]
        contributions[sid] = role
        tiles[sid] = Tile(sid, src["name"], role, "Contribution", None, None, (comp.id,), probe.id, sid)

    channels: dict[str, str] = {}
    auto: set[str] = set()
    for ch in cfg["channels"]:
        cid = ch["id"]
        channels[cid] = ch["name"]
        if ch.get("auto_changeover"):
            auto.add(cid)
        upstream: tuple[str, ...] = ()
        if ch.get("input"):
            inputs[cid] = ch["input"]
            upstream = (component_id("link", ch["input"], None),)
            feed = ch["input"]
        else:
            items = [_asset(lib, a) for a in ch["playlist"]]
            playlists[cid] = [x for a in items for x in ((a, _asset(lib, ad)) if ad else (a,))]
            feed = cid
        for side in SIDES:
            chain = []
            for system in PATH_SYSTEMS:
                c = Component(
                    component_id(system, cid, side), system, cid, side, f"{system.replace('_', ' ')} {cid} {side}"
                )
                components[c.id] = c
                chain.append(c.id)
            probe = Component(component_id("probe", cid, side), "probe", cid, side, f"Probe {cid} {side}")
            components[probe.id] = probe
            tid = f"{cid}-{side}"
            main = side == "A"
            tiles[tid] = Tile(
                tid,
                ch["name"],
                "playout" if main else "backup",
                "Playout A" if main else "Playout B (backup)",
                cid,
                side,
                upstream + tuple(chain),
                probe.id,
                feed,
            )

    layouts = [
        Layout(lo["id"], lo["name"], lo["columns"], lo["rows"], _place(lo["columns"], lo["rows"], lo["cells"]))
        for lo in cfg.get("layouts", [])
    ]
    for lo in layouts:
        unknown = [c[0] for c in lo.cells if c[0] not in tiles]
        if unknown:
            raise ValueError(f"layout {lo.id} names unknown sources {unknown}")
    return Estate(
        version=str(cfg.get("version", 1)),
        multiviewer_id=cfg.get("multiviewer_id", "MV-1"),
        channels=channels,
        inputs=inputs,
        components=components,
        tiles=tiles,
        playlists=playlists,
        layouts=layouts,
        library_built=bool(lib),
        contributions=contributions,
        auto_changeover=frozenset(auto),
    )
