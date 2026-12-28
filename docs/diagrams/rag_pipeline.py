# ruff: noqa: E501  (SVG markup lines)
"""Builds docs/images/rag-pipeline.svg: MIVA's RAG pipeline (ingestion -> Neo4j -> retrieval -> the agents, and the
learning loop back), animated with one document and one past incident going in and one search coming out.

    uv run python docs/diagrams/rag_pipeline.py

The same look and helpers as incident_flow.py (pure SVG + SMIL, plays in a GitHub README). The numbers on it (top
10, top 5, 2 searches, 768 dims) are read from miva_config, and `check()` refuses to write the file unless:
- the four collections are the ones miva_graph.knowledge defines, and the access levels are miva_contracts' own,
- every relationship drawn in the graph is one the ingestion service writes (apps/ingestion .../neo4j_store.py),
- every arrow starts and ends on its boxes and runs through no other box, and no label overflows its box.
Edit NODES / ROUTES / STAGES here and run it again; never hand-edit the SVG.
"""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from incident_flow import AMBER, BG, BOX, CORAL, EDGE, MONO, MUTED, TEAL, TEXT, VIOLET, text  # noqa: E402
from miva_config import Settings  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs" / "images" / "rag-pipeline.svg"
STORE_SRC = ROOT / "apps" / "ingestion" / "miva_ingestion" / "neo4j_store.py"
W, H = 1600, 900
STAGE_S = 4.0
CFG = Settings(_env_file=None)
K = CFG.knowledge

STAGES = [
    ("Ingest a document", "parse → text · images · tables",
     "A runbook comes in: parsed into text, images and tables", "(skipped if its file hash is unchanged)."),
    ("Tag + embed", "one graph write per document",
     "Text in semantic chunks, Gemini describes each image, tables in row", f"groups; all tagged and embedded ({K.embedding_dim} dims) into Neo4j."),
    ("Past incidents", "descriptions → incident_chunks",
     "A past incident: its two descriptions are redacted, chunked and", "embedded; work notes, root cause and resolution sit on the node."),
    ("Access levels", "set by code, deny by default",
     "A search starts with the caller's levels (knowledge_access.yaml):", "MIVA itself sees all four, an operator console only two."),
    ("Vector search", f"top {K.document_candidates} candidates",
     "The query is embedded the same way as the chunks; the access", "filter runs inside the Neo4j query, so nothing above it leaves."),
    ("Rerank", f"cross-encoder → top {K.document_k}",
     "A local cross-encoder reads each (query, chunk) pair; under the", "relevance floor it is dropped. No chunk left: findings only."),
    ("Gather + answer", "context → the agents",
     "The best sources come back with their work notes, images and", f"tables, fenced as untrusted; at most {CFG.agents.max_doc_searches} document searches per plan."),
    ("Learn", "closed incident → knowledge",
     "When an SRE closes a reviewed incident, the learning loop sends it", "to ingestion: next time, it is one of the past incidents retrieved."),
]  # fmt: skip
T = len(STAGES) * STAGE_S


def at(stage: int, frac: float = 0.0) -> float:
    return (stage - 1 + frac) * STAGE_S


def _kt(*secs: float) -> str:
    return ";".join(f"{min(max(s / T, 0.0), 1.0):.4f}" for s in secs)


def window(start: float, end: float, on: str = "1", fade: float = 0.25) -> str:
    fade = min(fade, (end - start) / 3)
    return (f'<animate attributeName="opacity" dur="{T:g}s" repeatCount="indefinite" calcMode="linear" '
            f'keyTimes="{_kt(0, start, start + fade, end - fade, end, T)}" values="0;0;{on};{on};0;0"/>')  # fmt: skip


def dot(d: str, start: float, end: float, colour: str, r: float = 6.0) -> str:
    motion = (f'<animateMotion dur="{T:g}s" repeatCount="indefinite" calcMode="linear" path="{d}" '
              f'keyTimes="{_kt(0, start, end, T)}" keyPoints="0;0;1;1"/>')  # fmt: skip
    return (f'<g opacity="0">{window(start, end, fade=0.1)}<circle r="{r * 2.2}" fill="{colour}" opacity="0.25" '
            f'filter="url(#blur)"/><circle r="{r}" fill="{colour}"/><circle r="{r / 2.4}" fill="#fff"/>{motion}</g>')  # fmt: skip


# ----------------------------------------------------------------------------------------- the boxes
@dataclass(frozen=True)
class Node:
    x: float
    y: float
    w: float
    h: float
    kind: str = "box"  # box | frame (a panel or lane: arrows may cross its border) | cyl | gnode (graph sketch)
    title: str = ""
    lines: tuple[str, ...] = ()
    colour: str = EDGE

    @property
    def r(self) -> float:
        return self.x + self.w

    @property
    def b(self) -> float:
        return self.y + self.h

    @property
    def cx(self) -> float:
        return self.x + self.w / 2

    @property
    def cy(self) -> float:
        return self.y + self.h / 2


def B(x, y, w, h, title, *lines, colour=EDGE, kind="box") -> Node:
    return Node(x, y, w, h, kind, title, tuple(lines), colour)


COLLECTION_NAMES = ["incident_chunks", "document_chunks", "image_descriptions", "table_chunks"]
NODES: dict[str, Node] = {
    # ingestion
    "ingestion": B(30, 230, 410, 540, "Ingestion service", kind="frame", colour=TEAL),
    "lane_docs": B(44, 320, 382, 240, "Documents · runbooks, manuals", kind="frame", colour=TEAL),
    "parse": B(60, 352, 350, 40, "parse · skip if unchanged", "PDF, DOCX, Markdown → text · images · tables"),
    "text": B(60, 418, 112, 60, "text", "redact →", "semantic split"),
    "images": B(179, 418, 112, 60, "images", "Gemini reads", "each image"),
    "tables": B(298, 418, 112, 60, "tables", "markdown row", "groups"),
    "tag_docs": B(60, 510, 350, 40, "tag + embed", f"tags by vocabulary · Gemini embeddings, {K.embedding_dim} dims"),
    "lane_inc": B(44, 572, 382, 186, "Past incidents", kind="frame", colour=TEAL),
    "record": B(60, 602, 350, 36, "incident record", "descriptions · work notes · root cause · resolution"),
    "redact": B(60, 656, 350, 36, "redact → recursive chunks", "only the two descriptions are embedded"),
    "tag_inc": B(60, 710, 350, 36, "tag + embed", "+ the record's own facts → the Incident node"),
    # Neo4j
    "neo4j": B(490, 230, 500, 540, "Neo4j", kind="frame", colour=VIOLET),
    **{c: B(508 + i * 120, 290, 110, 60, c, kind="cyl", colour=VIOLET) for i, c in enumerate(COLLECTION_NAMES)},
    "Channel": B(510, 403, 110, 34, "Channel", kind="gnode"),
    "Symptom": B(685, 403, 120, 34, "Symptom", kind="gnode"),
    "System": B(870, 403, 110, 34, "System", kind="gnode"),
    "Ticket": B(510, 503, 96, 34, "Ticket", kind="gnode"),
    "Incident": B(685, 500, 120, 40, "Incident", kind="gnode", colour=TEAL),
    "WorkNote": B(884, 503, 96, 34, "WorkNote", kind="gnode"),
    "Team": B(510, 603, 110, 34, "Team", kind="gnode"),
    "Document": B(685, 603, 120, 34, "Document", kind="gnode", colour=TEAL),
    "Component": B(870, 603, 110, 34, "Component", kind="gnode"),
    "DocImage": B(595, 683, 110, 34, "DocImage", kind="gnode"),
    "DocTable": B(785, 683, 110, 34, "DocTable", kind="gnode"),
    # retrieval
    "retrieval": B(1040, 230, 290, 540, "Retrieval", kind="frame", colour=AMBER),
    "access": B(1056, 290, 258, 70, "access levels", "policies/knowledge_access.yaml", "caller set by code · deny by default", colour=AMBER),
    "vector": B(1056, 380, 258, 70, "vector search", "query embedded like the chunks", f"top {K.document_candidates} · access filter in the query"),
    "rerank": B(1056, 470, 258, 70, "cross-encoder rerank", "local MiniLM · lexical fallback", "under the relevance floor: dropped", colour=VIOLET),
    "topk": B(1056, 560, 258, 70, f"top {K.document_k} sources", "past incidents or documents", "in rerank order"),
    "gather": B(1056, 650, 258, 70, "gather context", "incidents: work notes, root cause", "documents: section images, tables"),
    # consumers
    "trouble": B(1370, 430, 200, 132, "Troubleshooting agent", f"evidence: {K.incident_k} similar", "past incidents",
                 f"≤ {CFG.agents.max_doc_searches} document searches / plan", "citations checked by code", "context fenced as untrusted", colour=VIOLET),  # fmt: skip
    "console": B(1370, 600, 200, 100, "Console agents", "SRE / operator, via MCP", "search_past_incidents", "search_documents"),
    # learning loop
    "closed": B(1130, 784, 200, 48, "Incident closed", "an SRE reviewed the summary", colour=CORAL),
    "learning": B(760, 784, 250, 48, "learning loop", "backend learning/ · built by code", colour=CORAL),
}  # fmt: skip

# The graph sketch: (from, relationship, to), each one the ingestion service writes.
RELS = [
    ("Incident", "AFFECTS", "Channel"), ("Incident", "HAS_SYMPTOM", "Symptom"), ("Incident", "INVOLVES", "System"),
    ("Incident", "TRACKED_IN", "Ticket"), ("WorkNote", "NOTE_ON", "Incident"), ("Incident", "OWNED_BY", "Team"),
    ("Incident", "CITES", "Document"), ("Incident", "ORIGINATED_AT", "Component"),
    ("DocImage", "IN_DOCUMENT", "Document"), ("DocTable", "IN_DOCUMENT", "Document"),
]  # fmt: skip


@dataclass
class Route:
    src: str
    dst: str
    pts: list[tuple[float, float]]
    colour: str = TEAL
    group: str = ""

    @property
    def d(self) -> str:
        return "M" + " L".join(f"{x:g},{y:g}" for x, y in self.pts)


ROUTES: dict[str, Route] = {
    **{f"split_{k}": Route("parse", k, [(235, 392), (235, 400), (NODES[k].cx, 400), (NODES[k].cx, 418)], group="split")
       for k in ("text", "images", "tables")},
    **{f"join_{k}": Route(k, "tag_docs", [(NODES[k].cx, 478), (NODES[k].cx, 492), (235, 492), (235, 510)], group="join")
       for k in ("text", "images", "tables")},
    "docs_store": Route("tag_docs", "neo4j", [(410, 530), (490, 530)]),
    "record_redact": Route("record", "redact", [(235, 638), (235, 656)]),
    "redact_tag": Route("redact", "tag_inc", [(235, 692), (235, 710)]),
    "inc_store": Route("tag_inc", "neo4j", [(410, 728), (490, 728)]),
    "access_vector": Route("access", "vector", [(1185, 360), (1185, 380)], AMBER),
    "candidates": Route("neo4j", "vector", [(990, 415), (1056, 415)], VIOLET),
    "vector_rerank": Route("vector", "rerank", [(1185, 450), (1185, 470)]),
    "rerank_topk": Route("rerank", "topk", [(1185, 540), (1185, 560)]),
    "topk_gather": Route("topk", "gather", [(1185, 630), (1185, 650)]),
    "to_trouble": Route("gather", "trouble", [(1314, 685), (1350, 685), (1350, 496), (1370, 496)], group="out"),
    "to_console": Route("gather", "console", [(1314, 685), (1370, 685)], group="out"),
    "closed_learning": Route("closed", "learning", [(1130, 808), (1010, 808)], CORAL),
    "learn_ingest": Route("learning", "record", [(760, 808), (38, 808), (38, 620), (60, 620)], CORAL),
}  # fmt: skip


# ----------------------------------------------------------------------------------------- the checks
def text_w(s: str, size: float, mono: bool = False) -> float:
    return len(s) * size * (0.6 if mono else 0.56)


def _clip(a: Node, b: Node) -> tuple[tuple[float, float], tuple[float, float]]:
    """The straight line between two graph nodes' centres, cut at both boxes' borders."""
    dx, dy = b.cx - a.cx, b.cy - a.cy

    def t(n: Node) -> float:
        return min((n.w / 2) / abs(dx) if dx else math.inf, (n.h / 2) / abs(dy) if dy else math.inf)

    ta, tb = t(a), 1 - t(b)
    return (a.cx + dx * ta, a.cy + dy * ta), (a.cx + dx * tb, a.cy + dy * tb)


def check() -> None:
    from miva_contracts.knowledge import ACCESS_LEVELS
    from miva_graph.knowledge import COLLECTIONS

    assert COLLECTION_NAMES == [c.name for c in COLLECTIONS], "the collections differ from miva_graph.knowledge"
    assert tuple(LEVELS) == ACCESS_LEVELS, "the access levels differ from miva_contracts.knowledge"
    src = STORE_SRC.read_text()
    for a, rel, b in RELS:
        assert f"[:{rel}]" in src or f"[:{rel} " in src, f"ingestion never writes {rel}"
        assert a in src and b in src, f"{a} / {b} are not labels the ingestion service writes"
    solid = {k: n for k, n in NODES.items() if n.kind != "frame"}
    for name, r in ROUTES.items():
        segs = list(zip(r.pts, r.pts[1:], strict=False))
        for (x1, y1), (x2, y2) in segs:
            assert x1 == x2 or y1 == y2, f"{name}: not orthogonal"
        (lx1, ly1), (lx2, ly2) = segs[-1]
        assert abs(lx2 - lx1) + abs(ly2 - ly1) >= 18, f"{name}: last run too short for an arrowhead"
        for (px, py), key in ((r.pts[0], r.src), (r.pts[-1], r.dst)):
            n = NODES[key]
            on = (n.x <= px <= n.r and py in (n.y, n.b)) or (n.y <= py <= n.b and px in (n.x, n.r))
            assert on, f"{name}: ({px}, {py}) is not on the edge of {key}"
        for (x1, y1), (x2, y2) in segs:
            for k in range(1, 100):
                px, py = x1 + (x2 - x1) * k / 100, y1 + (y2 - y1) * k / 100
                for key, n in solid.items():
                    if key not in (r.src, r.dst):
                        assert not (n.x < px < n.r and n.y < py < n.b), f"{name} runs through {key}"
    for a, _, b in RELS:
        (x1, y1), (x2, y2) = _clip(NODES[a], NODES[b])
        for k in range(1, 100):
            px, py = x1 + (x2 - x1) * k / 100, y1 + (y2 - y1) * k / 100
            for key, n in solid.items():
                if key not in (a, b):
                    assert not (n.x < px < n.r and n.y < py < n.b), f"{a} → {b} runs through {key}"
    for key, n in NODES.items():
        if n.kind == "box":
            assert text_w(n.title, 13.5, True) <= n.w - 16, f"{key}: title overflows"
            for s in n.lines:
                assert text_w(s, 11.5) <= n.w - 16, f"{key}: '{s}' overflows"
        if n.kind in ("gnode", "cyl"):
            parts = n.title.replace("_d", "_\nd").split("\n") if n.kind == "cyl" and len(n.title) > 16 else [n.title]
            assert all(text_w(p, 11 if n.kind == "cyl" else 13, True) <= n.w - 8 for p in parts), f"{key}: overflows"


LEVELS = ["general", "operations", "engineering", "restricted"]


# ----------------------------------------------------------------------------------------- drawing
def draw(key: str, n: Node) -> str:
    if n.kind == "frame":
        out = (f'<rect x="{n.x}" y="{n.y}" width="{n.w}" height="{n.h}" rx="12" fill="{n.colour}" fill-opacity="0.03" '
               f'stroke="{n.colour}" stroke-opacity="0.55" stroke-width="1.5"/>')  # fmt: skip
        big = key in ("ingestion", "neo4j", "retrieval")
        out += text(n.x + 16, n.y + (26 if big else 18), n.title, 20 if big else 13, TEXT if big else TEAL, 700)
        return out
    if n.kind == "cyl":
        ry = 9
        out = (f'<path d="M{n.x},{n.y + ry} V{n.b - ry} A{n.w / 2},{ry} 0 0 0 {n.r},{n.b - ry} V{n.y + ry}" '
               f'fill="{BOX}" stroke="{n.colour}" stroke-width="2"/>'
               f'<ellipse cx="{n.cx}" cy="{n.y + ry}" rx="{n.w / 2}" ry="{ry}" fill="#2A2440" stroke="{n.colour}" stroke-width="2"/>')  # fmt: skip
        parts = n.title.replace("_d", "_\nd").split("\n") if len(n.title) > 16 else [n.title]
        for i, p in enumerate(parts):
            out += text(n.cx, n.cy + 9 + (i - (len(parts) - 1) / 2) * 14, p, 11, TEXT, 600, "middle", MONO)
        return out
    if n.kind == "gnode":
        return (f'<rect x="{n.x}" y="{n.y}" width="{n.w}" height="{n.h}" rx="8" fill="{BOX}" stroke="{n.colour}" '
                f'stroke-width="1.6"/>' + text(n.cx, n.cy + 5, n.title, 13, TEXT, 700, "middle", MONO))  # fmt: skip
    out = (f'<rect x="{n.x}" y="{n.y}" width="{n.w}" height="{n.h}" rx="8" fill="#232931" stroke="{n.colour}" '
           f'stroke-width="1.6"/>' + text(n.x + 12, n.y + (17 if n.h <= 40 else 21), n.title, 13.5, TEXT, 700, family=MONO))  # fmt: skip
    for i, s in enumerate(n.lines):
        amber = s.startswith("context fenced")
        y = n.y + (32 if n.h <= 40 else 39) + i * 15
        out += text(n.x + 12, y, s, 11.5, AMBER if amber else MUTED, 600 if amber else 400)
    return out


def glow(key: str, colour: str, windows: list[tuple[float, float]]) -> str:
    n = NODES[key]
    return "".join(
        f'<rect x="{n.x - 4}" y="{n.y - 4}" width="{n.w + 8}" height="{n.h + 8}" rx="11" fill="{colour}" '
        f'fill-opacity="0.14" stroke="{colour}" stroke-width="2.5" opacity="0">{window(s, e)}</rect>'
        for s, e in windows
    )


def build() -> str:
    check()
    names = {TEAL: "teal", AMBER: "amber", CORAL: "coral", VIOLET: "violet", MUTED: "muted"}
    s = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" role="img" '
         f'aria-label="MIVA RAG pipeline, animated: documents and past incidents are ingested into Neo4j (graph and four '
         f'vector collections); a search applies the caller access levels, vector search, a cross-encoder rerank and '
         f'gathers context for the troubleshooting and console agents; closed incidents are learned">']  # fmt: skip
    markers = "".join(
        f'<marker id="arrow-{n}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
        f'orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="{c}"/></marker>'
        for c, n in names.items()
    )
    s.append(f"""<title>MIVA: the RAG pipeline</title><defs>
<filter id="blur" x="-1" y="-1" width="3" height="3"><feGaussianBlur stdDeviation="5"/></filter>
<pattern id="grid" width="24" height="24" patternUnits="userSpaceOnUse">
<path d="M24 0H0V24" fill="none" stroke="#FFFFFF" stroke-opacity="0.045" stroke-width="1"/></pattern>{markers}</defs>
<rect width="{W}" height="{H}" fill="{BG}"/><rect width="{W}" height="{H}" fill="url(#grid)"/>""")
    bars = ["#FFFFFF", "#F2D024", "#1FD3E0", "#2BC253", "#D23BD9", "#E5323B", "#2F5BEA"]
    s += [
        f'<rect x="{i * W / 7:.1f}" y="0" width="{W / 7 + 1:.1f}" height="6" fill="{c}"/>' for i, c in enumerate(bars)
    ]

    s.append(text(34, 94, "MIVA", 68, weight=800))
    s.append(f'<line x1="222" y1="40" x2="222" y2="104" stroke="{EDGE}" stroke-width="2"/>')
    s.append(text(244, 70, "RAG pipeline", 30, weight=700))
    s.append(text(244, 99, "Ingest once · retrieve per question · learn from every closed incident", 17, MUTED))
    for i, (name, _short, line1, line2) in enumerate(STAGES, 1):
        s.append(f'<g opacity="0">{window(at(i, 0.02), at(i, 0.98))}' + text(34, 140, f"{i} · {name}", 15, TEAL, 700)
                 + text(34, 162, line1, 14.5) + text(34, 182, line2, 14.5) + "</g>")  # fmt: skip
    s.append(
        f'<rect x="1090" y="20" width="480" height="196" rx="10" fill="{BOX}" stroke="{EDGE}" stroke-width="1.5"/>'
    )
    s.append(text(1108, 48, "Ingest · retrieve · learn", 19, weight=700))
    for i, (name, short, _, _) in enumerate(STAGES, 1):
        y = 58 + (i - 1) * 19
        s.append(f'<rect x="1097" y="{y - 3}" width="466" height="23" rx="6" fill="{TEAL}" fill-opacity="0.13" '
                 f'stroke="{TEAL}" stroke-width="2" opacity="0">{window(at(i, 0.02), at(i, 0.98))}</rect>')  # fmt: skip
        s.append(f'<circle cx="1116" cy="{y + 8.5}" r="8" fill="#2B323C"/>' + text(1116, y + 13, str(i), 11, TEXT, 700, "middle")
                 + text(1132, y + 13, f"{name}: {short}", 13))  # fmt: skip

    # frames first, then the panel captions
    for key, n in NODES.items():
        if n.kind == "frame":
            s.append(draw(key, n))
    s.append(text(46, 274, "apps/ingestion · its own service (:8030)", 12, MUTED, family=MONO))
    s.append(f'<rect x="46" y="286" width="364" height="24" rx="6" fill="{AMBER}" fill-opacity="0.08" stroke="{AMBER}" stroke-width="1.3"/>'
             + text(228, 302, "redacts emails, phone numbers and secrets before storing", 11.5, AMBER, 600, "middle"))  # fmt: skip
    s.append(text(506, 274, "graph + four vector indexes (cosine)", 12, MUTED, family=MONO))
    s.append(
        text(
            749,
            372,
            "chunks: CHUNK_OF → Incident / Document · MENTIONS → Channel, Symptom, System",
            11,
            VIOLET,
            600,
            "middle",
        )
    )
    s.append(f'<rect x="506" y="735" width="468" height="24" rx="6" fill="{AMBER}" fill-opacity="0.08" stroke="{AMBER}" stroke-width="1.3"/>'
             + text(740, 751, "access_level on every chunk: " + " · ".join(LEVELS), 11.5, AMBER, 600, "middle"))  # fmt: skip
    s.append(text(1056, 274, "backend rag/ · per search", 12, MUTED, family=MONO))
    s.append(text(1185, 750, "nothing reaches the floor → findings only, no plan", 11.5, AMBER, 600, "middle"))

    # the graph sketch
    for a, _rel, b in RELS:
        (x1, y1), (x2, y2) = _clip(NODES[a], NODES[b])
        s.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="{MUTED}" stroke-opacity="0.8" '
                 f'stroke-width="1.4" marker-end="url(#arrow-muted)"/>')  # fmt: skip
    for a, rel, b in RELS:
        (x1, y1), (x2, y2) = _clip(NODES[a], NODES[b])
        mx, my = (x1 + x2) / 2, (y1 + y2) / 2
        if y1 == y2:
            my -= 9
        w = text_w(rel, 10, True) + 8
        s.append(f'<rect x="{mx - w / 2:.1f}" y="{my - 8:.1f}" width="{w:.1f}" height="15" rx="3" fill="{BG}"/>'
                 + text(mx, my + 3.5, rel, 10, MUTED, 600, "middle", MONO))  # fmt: skip

    for r in ROUTES.values():
        s.append(f'<path d="{r.d}" fill="none" stroke="{r.colour}" stroke-opacity="0.85" stroke-width="2" '
                 f'marker-end="url(#arrow-{names[r.colour]})"/>')  # fmt: skip
    s.append(text(400, 800, "POST /ingest/incidents · retrieved next time", 12.5, CORAL, 600, "middle"))
    for key, n in NODES.items():
        if n.kind != "frame":
            s.append(draw(key, n))

    s.append(f'<rect x="30" y="848" width="1540" height="40" rx="9" fill="{BOX}" stroke="{EDGE}" stroke-width="1.5"/>')
    s.append(text(48, 873, "Logged per search: caller, levels, candidates kept, ids, best score, reranker, ms (never the query text) · "
                  "offline evals: hit@3, MRR, nDCG@5, no access violations", 12.5, MUTED))  # fmt: skip

    # ------------------------------------------------------------------- animated: one document, one incident, one search
    R = {k: r.d for k, r in ROUTES.items()}
    a: list[str] = []
    a.append(glow("parse", TEAL, [(at(1, 0.02), at(1, 0.5))]))
    for i, k in enumerate(("text", "images", "tables")):
        a.append(dot(R[f"split_{k}"], at(1, 0.3), at(1, 0.6), TEAL, 5))
        a.append(glow(k, VIOLET if k == "images" else TEAL, [(at(1, 0.55 + i * 0.05), at(2, 0.25))]))
    for k in ("text", "images", "tables"):
        a.append(dot(R[f"join_{k}"], at(2, 0.05), at(2, 0.3), TEAL, 5))
    a.append(glow("tag_docs", TEAL, [(at(2, 0.25), at(2, 0.6))]))
    a.append(dot(R["docs_store"], at(2, 0.45), at(2, 0.65), TEAL))
    for i, k in enumerate(
        ("document_chunks", "image_descriptions", "table_chunks", "Document", "DocImage", "DocTable")
    ):
        a.append(glow(k, VIOLET, [(at(2, 0.62 + i * 0.04), at(2, 0.98))]))
    a.append(glow("record", TEAL, [(at(3, 0.02), at(3, 0.3))]))
    a.append(dot(R["record_redact"], at(3, 0.15), at(3, 0.28), TEAL, 5))
    a.append(glow("redact", TEAL, [(at(3, 0.25), at(3, 0.5))]))
    a.append(dot(R["redact_tag"], at(3, 0.4), at(3, 0.52), TEAL, 5))
    a.append(glow("tag_inc", TEAL, [(at(3, 0.5), at(3, 0.7))]))
    a.append(dot(R["inc_store"], at(3, 0.6), at(3, 0.75), TEAL))
    for i, k in enumerate(("incident_chunks", "Incident", "WorkNote", "Channel", "Symptom", "Team", "Ticket")):
        a.append(glow(k, TEAL if k != "incident_chunks" else VIOLET, [(at(3, 0.72 + i * 0.03), at(3, 0.98))]))
    a.append(glow("trouble", VIOLET, [(at(4, 0.02), at(4, 0.3))]))
    a.append(glow("access", AMBER, [(at(4, 0.2), at(4, 0.98))]))
    a.append(dot(R["access_vector"], at(5, 0.02), at(5, 0.15), AMBER, 5))
    a.append(glow("vector", TEAL, [(at(5, 0.12), at(5, 0.98))]))
    for i, k in enumerate(COLLECTION_NAMES):
        a.append(glow(k, VIOLET, [(at(5, 0.15 + i * 0.05), at(5, 0.6))]))
    a.append(dot(R["candidates"], at(5, 0.5), at(5, 0.75), VIOLET))
    a.append(dot(R["vector_rerank"], at(6, 0.02), at(6, 0.15), TEAL, 5))
    a.append(glow("rerank", VIOLET, [(at(6, 0.12), at(6, 0.6))]))
    a.append(dot(R["rerank_topk"], at(6, 0.5), at(6, 0.65), TEAL, 5))
    a.append(glow("topk", TEAL, [(at(6, 0.62), at(6, 0.98))]))
    a.append(dot(R["topk_gather"], at(7, 0.02), at(7, 0.15), TEAL, 5))
    a.append(glow("gather", TEAL, [(at(7, 0.12), at(7, 0.6))]))
    a.append(
        glow("Incident", TEAL, [(at(7, 0.12), at(7, 0.45))]) + glow("WorkNote", TEAL, [(at(7, 0.15), at(7, 0.45))])
    )
    a.append(dot(R["to_trouble"], at(7, 0.45), at(7, 0.75), TEAL))
    a.append(dot(R["to_console"], at(7, 0.45), at(7, 0.65), TEAL, 5))
    a.append(glow("trouble", VIOLET, [(at(7, 0.7), at(7, 0.98))]))
    a.append(glow("console", TEAL, [(at(7, 0.62), at(7, 0.98))]))
    a.append(glow("closed", CORAL, [(at(8, 0.02), at(8, 0.35))]))
    a.append(dot(R["closed_learning"], at(8, 0.15), at(8, 0.3), CORAL))
    a.append(glow("learning", CORAL, [(at(8, 0.28), at(8, 0.55))]))
    a.append(dot(R["learn_ingest"], at(8, 0.45), at(8, 0.85), CORAL))
    a.append(glow("record", CORAL, [(at(8, 0.82), at(8, 0.98))]))
    s.append("<g>" + "".join(a) + "</g></svg>")
    return "\n".join(s) + "\n"


if __name__ == "__main__":
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(build())
    print(f"wrote {OUT} ({OUT.stat().st_size // 1024} KB, {T:g} s loop)")
