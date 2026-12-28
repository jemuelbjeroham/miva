# ruff: noqa: E501  (SVG markup lines)
"""Builds docs/images/agent-graphs.svg: the two LangGraph graphs in apps/backend/miva_backend/graph.py, animated
with one SEV1 incident walking through them (including a re-plan).

    uv run python docs/diagrams/agent_graphs.py

The same look and drawing helpers as incident_flow.py (pure SVG + SMIL, plays in a GitHub README). `check()`
refuses to write the file unless:
- the edges drawn are exactly the edges LangGraph compiles from graph.py (both graphs, router functions included),
- every arrow starts and ends on its boxes and runs through no other box,
- two arrows cross only where a hop is drawn, and no label overflows its box.
Edit NODES / ROUTES / STAGES here and run it again; never hand-edit the SVG.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from incident_flow import AMBER, BG, BOX, CORAL, EDGE, MONO, MUTED, TEAL, TEXT, VIOLET, text  # noqa: E402

OUT = Path(__file__).resolve().parents[1] / "images" / "agent-graphs.svg"
W, H = 1600, 900
STAGE_S = 4.0
DY = 35  # every y below is laid out from the panels' top and moved down by this much

STAGES = [
    ("classify", "Severity agent",
     "A SEV1 signal comes in: Jev (TypeSafe) rates it SEV1–SEV4,", "with Gemini as the fallback when Jev is unsure or down."),
    ("route", "Router agent",
     "The router names the fault domain and the owning team:", "the rule, T1 correlation, Jev, Gemini, else the fallback team."),
    ("fan_out", "parallel branches",
     "policies/severity.yaml picks the branches for SEV1: alert, bridge,", "troubleshooting and paging, all at once."),
    ("plan", "Troubleshooting agent",
     "The troubleshooting branch runs the remediation graph:", "evidence + RAG (runbooks, past incidents) → a plan."),
    ("execute", "Executor agent",
     "The executor runs the plan step by step via MCP:", "reads at once, every action waits for an SRE's Approve."),
    ("replan", "handed back",
     "The executor hands back: the troubleshooting agent", "re-plans with what already ran (at most max_replans = 1)."),
    ("execute again", "→ END",
     "after_plan sends the new plan to the executor;", "after_execute ends the loop."),
    ("finalize", "→ END",
     "Every branch has written its own section of the incident state;", "finalize archives the incident to Neo4j."),
]  # fmt: skip
T = len(STAGES) * STAGE_S


def at(stage: int, frac: float = 0.0) -> float:
    return (stage - 1 + frac) * STAGE_S


# ----------------------------------------------------------------------------------------- SMIL helpers (this loop)
def _kt(*secs: float) -> str:
    return ";".join(f"{min(max(s / T, 0.0), 1.0):.4f}" for s in secs)


def window(start: float, end: float, on: str = "1", fade: float = 0.25) -> str:
    fade = min(fade, (end - start) / 3)
    return (f'<animate attributeName="opacity" dur="{T:g}s" repeatCount="indefinite" calcMode="linear" '
            f'keyTimes="{_kt(0, start, start + fade, end - fade, end, T)}" values="0;0;{on};{on};0;0"/>')  # fmt: skip


def dot(d: str, start: float, end: float, colour: str, r: float = 6.5) -> str:
    motion = (f'<animateMotion dur="{T:g}s" repeatCount="indefinite" calcMode="linear" path="{d}" '
              f'keyTimes="{_kt(0, start, end, T)}" keyPoints="0;0;1;1"/>')  # fmt: skip
    return (f'<g opacity="0">{window(start, end, fade=0.1)}<circle r="{r * 2.2}" fill="{colour}" opacity="0.25" '
            f'filter="url(#blur)"/><circle r="{r}" fill="{colour}"/><circle r="{r / 2.4}" fill="#fff"/>{motion}</g>')  # fmt: skip


# ----------------------------------------------------------------------------------------- the nodes
@dataclass(frozen=True)
class Node:
    graph: str  # "incident" | "remediation"
    code: str  # the LangGraph node id ("__start__" / "__end__" for the pills)
    x: float
    y: float
    w: float
    h: float
    kind: str = "box"  # box | pill | diamond (a router function, not a node)
    title: str = ""
    lines: tuple[str, ...] = ()
    colour: str = VIOLET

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


def _n(graph, code, x, y, w, h, kind="box", title="", lines=(), colour=VIOLET) -> Node:
    return Node(graph, code, x, y + DY, w, h, kind, title or code, tuple(lines), colour)


BRANCH_X = [67, 279, 491, 703]
NODES: dict[str, Node] = {
    # incident graph (panel A)
    "i_start": _n("incident", "__start__", 420, 233, 120, 34, "pill", "START", colour=TEAL),
    "classify": _n("incident", "classify", 260, 290, 440, 60, lines=["Severity agent · Jev (TypeSafe), Gemini fallback → SEV1–SEV4"]),
    "route": _n("incident", "route", 260, 375, 440, 70, lines=["Router agent · fault domain → owning team", "rule → T1 → Jev → Gemini → fallback team"]),
    "fan_out": _n("incident", "fan_out", 330, 467, 300, 76, "diamond", lines=["branches from severity.yaml"], colour=TEAL),
    "alert": _n("incident", "alert", BRANCH_X[0], 615, 190, 60, lines=["SRE console alarm"], colour=CORAL),
    "meeting_manager": _n("incident", "meeting_manager", BRANCH_X[1], 615, 190, 60, lines=["Meet bridge · MIVA joins"], colour=TEAL),
    "troubleshooting_agent": _n("incident", "troubleshooting_agent", BRANCH_X[2], 615, 190, 60, lines=["runs the remediation graph"]),
    "caller_agent": _n("incident", "caller_agent", BRANCH_X[3], 615, 190, 60, lines=["phones the on-call ladder"], colour=CORAL),
    "finalize": _n("incident", "finalize", 330, 735, 300, 50, lines=["archive to Neo4j"]),
    "i_end": _n("incident", "__end__", 420, 806, 120, 32, "pill", "END", colour=TEAL),
    # remediation graph (panel B)
    "r_start": _n("remediation", "__start__", 1195, 231, 120, 34, "pill", "START", colour=TEAL),
    "first_step": _n("remediation", "first_step", 1165, 283, 180, 64, "diamond", colour=TEAL),
    "plan": _n("remediation", "plan", 960, 390, 230, 84, lines=["Troubleshooting agent", "OpenAI first · Gemini fallback", "evidence + RAG → plan"]),
    "execute": _n("remediation", "execute", 1320, 390, 230, 84, lines=["Executor agent · Gemini", "step by step via MCP", "actions wait for Approve"]),
    "after_plan": _n("remediation", "after_plan", 985, 506, 180, 68, "diamond", colour=TEAL),
    "rp_end": _n("remediation", "__end__", 1030, 626, 90, 32, "pill", "END", colour=TEAL),
    "after_execute": _n("remediation", "after_execute", 1380, 605, 180, 70, "diamond", colour=TEAL),
    "replan": _n("remediation", "replan", 1150, 740, 190, 70, lines=["Troubleshooting agent,", "with what already ran"]),
    "re_end": _n("remediation", "__end__", 1425, 761, 90, 32, "pill", "END", colour=TEAL),
}  # fmt: skip
PANELS = {"incident": (30, 230, 880, 655), "remediation": (935, 230, 635, 655)}


# ----------------------------------------------------------------------------------------- the routes
@dataclass
class Route:
    src: str
    dst: str
    pts: list[tuple[float, float]]
    logical: list[tuple[str, str]] = field(default_factory=list)  # the LangGraph edges this line stands for
    colour: str = TEAL
    label: tuple[str, float, float] | None = None  # (text, x, y) beside the line
    group: str = ""  # lines of one router tree may share segments
    dashed: bool = False
    head: bool = True

    @property
    def d(self) -> str:
        return "M" + " L".join(f"{x:g},{y:g}" for x, y in self.pts)


def P(*pts: tuple[float, float]) -> list[tuple[float, float]]:
    return [(x, y + DY) for x, y in pts]


ROUTES: dict[str, Route] = {
    "start_classify": Route("i_start", "classify", P((480, 267), (480, 290)), [("__start__", "classify")]),
    "classify_route": Route("classify", "route", P((480, 350), (480, 375)), [("classify", "route")]),
    "route_fan": Route("route", "fan_out", P((480, 445), (480, 467))),
    "fan_alert": Route("fan_out", "alert", P((480, 543), (480, 568), (162, 568), (162, 615)), [("route", "alert")],
                       label=("SEV1 critical · SEV2 warning", 162, 592), group="fan"),
    "fan_meeting": Route("fan_out", "meeting_manager", P((480, 543), (480, 568), (374, 568), (374, 615)),
                         [("route", "meeting_manager")], label=("SEV1 · SEV2 on request", 374, 592), group="fan"),
    "fan_trouble": Route("fan_out", "troubleshooting_agent", P((480, 543), (480, 568), (586, 568), (586, 615)),
                         [("route", "troubleshooting_agent")], label=("SEV1–SEV3", 586, 592), group="fan"),
    "fan_caller": Route("fan_out", "caller_agent", P((480, 543), (480, 568), (798, 568), (798, 615)),
                        [("route", "caller_agent")], label=("SEV1 · SEV2 (page)", 798, 592), group="fan"),
    "fan_none": Route("fan_out", "finalize", P((480, 543), (480, 568), (480, 700)), [("route", "finalize")],
                      group="fan", dashed=True, head=False),
    **{f"join_{k}": Route(k, "finalize", P((NODES[k].cx, 675), (NODES[k].cx, 700), (480, 700), (480, 735)),
                          [(k, "finalize")], group="join")
       for k in ("alert", "meeting_manager", "troubleshooting_agent", "caller_agent")},
    "finalize_end": Route("finalize", "i_end", P((480, 785), (480, 806)), [("finalize", "__end__")]),
    # remediation
    "r_first": Route("r_start", "first_step", P((1255, 265), (1255, 283))),
    "first_plan": Route("first_step", "plan", P((1165, 315), (1075, 315), (1075, 390)), [("__start__", "plan")],
                        label=("new incident", 1118, 305)),
    "first_exec": Route("first_step", "execute", P((1345, 315), (1435, 315), (1435, 390)), [("__start__", "execute")],
                        label=("handoff: plan already posted", 1350, 299)),
    "plan_ap": Route("plan", "after_plan", P((1075, 474), (1075, 506))),
    "ap_exec": Route("after_plan", "execute", P((1165, 540), (1400, 540), (1400, 474)),
                     [("plan", "execute"), ("replan", "execute")], label=("plan ready + execute allowed", 1282, 531)),
    "ap_end": Route("after_plan", "rp_end", P((1075, 574), (1075, 626)), [("plan", "__end__"), ("replan", "__end__")],
                    label=("otherwise", 1083, 604)),
    "exec_ae": Route("execute", "after_execute", P((1470, 474), (1470, 605))),
    "ae_replan": Route("after_execute", "replan", P((1380, 640), (1290, 640), (1290, 740)), [("execute", "replan")]),
    "ae_end": Route("after_execute", "re_end", P((1470, 675), (1470, 761)), [("execute", "__end__")],
                    label=("otherwise", 1478, 722)),
    "loop": Route("replan", "after_plan", P((1150, 770), (960, 770), (960, 540), (985, 540)), label=("loop back", 1055, 762)),
    # the troubleshooting branch starts the remediation graph (not a LangGraph edge: a second graph)
    "starts": Route("troubleshooting_agent", "r_start", P((681, 660), (692, 660), (692, 718), (920, 718), (920, 248), (1195, 248)),
                    colour=VIOLET, label=("starts", 806, 711), dashed=True),
}  # fmt: skip
HOPS = {("starts", "join_troubleshooting_agent"), ("starts", "join_caller_agent"), ("starts", "join_meeting_manager"),
        ("starts", "join_alert")}  # fmt: skip
NOTES = [  # (lines, x, y)
    (["handed back and", "replans < max_replans (1)"], 1282, 683 + DY, "end"),
    (["Branches run in parallel and share nothing", "through the graph: each writes its own", "section of the incident state (Redis)."],
     650, 752 + DY, "start"),
]  # fmt: skip


# ----------------------------------------------------------------------------------------- the checks
def code_edges() -> dict[str, set[tuple[str, str]]]:
    from miva_backend.graph import build_graph, build_remediation_graph

    return {
        name: {(e.source, e.target) for e in g.get_graph().edges}
        for name, g in (("incident", build_graph()), ("remediation", build_remediation_graph()))
    }


def drawn_edges() -> dict[str, set[tuple[str, str]]]:
    out: dict[str, set[tuple[str, str]]] = {"incident": set(), "remediation": set()}
    for r in ROUTES.values():
        for e in r.logical:
            out[NODES[r.src].graph].add(e)
    return out


def text_w(s: str, size: float) -> float:
    return len(s) * size * 0.56


def _segs(r: Route):
    return list(zip(r.pts, r.pts[1:], strict=False))


def _cross(a, b) -> tuple[float, float] | None:
    """The interior crossing point of a horizontal and a vertical segment, if any."""
    (a1, a2), (b1, b2) = a, b
    ah, bh = a1[1] == a2[1], b1[1] == b2[1]
    if ah == bh:
        return None
    (h1, h2), (v1, v2) = (a, b) if ah else (b, a)
    y, x = h1[1], v1[0]
    if min(h1[0], h2[0]) < x < max(h1[0], h2[0]) and min(v1[1], v2[1]) < y < max(v1[1], v2[1]):
        return (x, y)
    return None


def check() -> None:
    code, drawn = code_edges(), drawn_edges()
    for g in code:
        missing, extra = code[g] - drawn[g], drawn[g] - code[g]
        assert not missing and not extra, f"{g} graph differs from graph.py: missing {missing}, extra {extra}"
    for name, r in ROUTES.items():
        for (x1, y1), (x2, y2) in _segs(r):
            assert x1 == x2 or y1 == y2, f"{name}: not orthogonal"
        last = _segs(r)[-1]
        if r.head:
            assert abs(last[1][0] - last[0][0]) + abs(last[1][1] - last[0][1]) >= 18, f"{name}: last run too short"
        s, t = NODES[r.src], NODES[r.dst]
        for px, py, node in ((*r.pts[0], s), (*r.pts[-1], t)):
            on_edge = (node.x <= px <= node.r and py in (node.y, node.b, node.cy)) or (
                node.y <= py <= node.b and px in (node.x, node.r, node.cx)
            )
            if r.group == "fan" and not r.head and node is t:  # the SEV4 line ends on the join bus
                continue
            assert on_edge, f"{name}: ({px}, {py}) is not on the edge of {node.code}"
        for (x1, y1), (x2, y2) in _segs(r):
            for k in range(1, 100):
                px, py = x1 + (x2 - x1) * k / 100, y1 + (y2 - y1) * k / 100
                for key, n in NODES.items():
                    if key in (r.src, r.dst):
                        continue
                    assert not (n.x < px < n.r and n.y < py < n.b), f"{name} runs through {key}"
    names = list(ROUTES)
    for i, a in enumerate(names):
        for b in names[i + 1 :]:
            ra, rb = ROUTES[a], ROUTES[b]
            if ra.group and ra.group == rb.group:
                continue
            for sa in _segs(ra):
                for sb in _segs(rb):
                    if _cross(sa, sb):
                        assert (a, b) in HOPS or (b, a) in HOPS, f"{a} crosses {b} at {_cross(sa, sb)}: add a hop"
    for key, n in NODES.items():
        if n.kind == "box":
            for s in n.lines:
                assert text_w(s, 11.5) <= n.w - 16, f"{key}: '{s}' overflows"
            assert len(n.title) * 13.5 * 0.6 <= n.w - 16, f"{key}: title overflows"  # monospace


# ----------------------------------------------------------------------------------------- drawing
def draw_node(n: Node) -> str:
    if n.kind == "pill":
        return (f'<rect x="{n.x}" y="{n.y}" width="{n.w}" height="{n.h}" rx="{n.h / 2}" fill="{BOX}" stroke="{n.colour}" '
                f'stroke-width="2"/>' + text(n.cx, n.cy + 6, n.title, 16, weight=700, anchor="middle"))  # fmt: skip
    if n.kind == "diamond":
        pts = f"{n.cx},{n.y} {n.r},{n.cy} {n.cx},{n.b} {n.x},{n.cy}"
        out = f'<polygon points="{pts}" fill="{BOX}" stroke="{n.colour}" stroke-width="2"/>'
        ty = n.cy + (5 if not n.lines else -2)
        out += text(n.cx, ty, n.title, 15, weight=700, anchor="middle", family=MONO)
        for i, s in enumerate(n.lines):
            out += text(n.cx, ty + 17 + i * 15, s, 11.5, MUTED, anchor="middle")
        return out
    out = (f'<rect x="{n.x}" y="{n.y}" width="{n.w}" height="{n.h}" rx="9" fill="{BOX}" stroke="{n.colour}" '
           f'stroke-width="2"/>')  # fmt: skip
    centred = n.w >= 300
    tx = n.cx if centred else n.x + 12
    anchor = "middle" if centred else "start"
    out += text(tx, n.y + 23, n.title, 13.5 if not centred else 15, weight=700, anchor=anchor, family=MONO)
    for i, s in enumerate(n.lines):
        amber = s.startswith("actions wait")
        out += text(tx, n.y + 42 + i * 16, s, 11.5, AMBER if amber else MUTED, 600 if amber else 400, anchor)
    return out


def glow(key: str, colour: str, windows: list[tuple[float, float]]) -> str:
    n, out = NODES[key], []
    for s, e in windows:
        if n.kind == "diamond":
            pts = f"{n.cx},{n.y - 5} {n.r + 7},{n.cy} {n.cx},{n.b + 5} {n.x - 7},{n.cy}"
            shape = f'<polygon points="{pts}"'
        else:
            rx = n.h / 2 + 3 if n.kind == "pill" else 11
            shape = f'<rect x="{n.x - 4}" y="{n.y - 4}" width="{n.w + 8}" height="{n.h + 8}" rx="{rx}"'
        out.append(f'{shape} fill="{colour}" fill-opacity="0.14" stroke="{colour}" stroke-width="2.5" opacity="0">'
                   f"{window(s, e)}</{'polygon' if n.kind == 'diamond' else 'rect'}>")  # fmt: skip
    return "".join(out)


def path_with_hops(name: str, r: Route) -> str:
    """The route's path, with a small arc wherever it hops over another route (HOPS)."""
    others = [ROUTES[b if a == name else a] for a, b in HOPS if name in (a, b) and a == name]
    d = f"M{r.pts[0][0]:g},{r.pts[0][1]:g}"
    for seg in _segs(r):
        hits = sorted({c for o in others for so in _segs(o) if (c := _cross(seg, so))},
                      key=lambda c: abs(c[0] - seg[0][0]) + abs(c[1] - seg[0][1]))  # fmt: skip
        (x1, y1), (x2, y2) = seg
        for cx, cy in hits:
            if x1 == x2:  # vertical: the arc bulges to the right
                sy = 1 if y2 > y1 else -1
                d += f" L{cx:g},{cy - 7 * sy:g} A7,7 0 0 {1 if sy > 0 else 0} {cx:g},{cy + 7 * sy:g}"
            else:
                sx = 1 if x2 > x1 else -1
                d += f" L{cx - 7 * sx:g},{cy:g} A7,7 0 0 {1 if sx > 0 else 0} {cx + 7 * sx:g},{cy:g}"
        d += f" L{x2:g},{y2:g}"
    return d


def build() -> str:
    check()
    s = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" role="img" '
         f'aria-label="MIVA agent graphs (LangGraph), animated: the incident graph classify, route, then alert, '
         f'meeting manager, troubleshooting and caller agents in parallel, then finalize; the remediation graph plan, '
         f'execute, re-plan">']  # fmt: skip
    names = {TEAL: "teal", AMBER: "amber", CORAL: "coral", VIOLET: "violet"}
    markers = "".join(
        f'<marker id="arrow-{n}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
        f'orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="{c}"/></marker>'
        for c, n in names.items()
    )
    s.append(f"""<title>MIVA: the agent graphs (LangGraph)</title><defs>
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
    s.append(text(244, 70, "Agent graphs (LangGraph)", 30, weight=700))
    s.append(text(244, 99, "apps/backend/miva_backend/graph.py · one SEV1 incident, re-plan included", 17, MUTED))
    for i, (name, who, line1, line2) in enumerate(STAGES, 1):
        s.append(f'<g opacity="0">{window(at(i, 0.02), at(i, 0.98))}' + text(34, 140, f"{i} · {name} · {who}", 15, TEAL, 700)
                 + text(34, 162, line1, 14.5) + text(34, 182, line2, 14.5) + "</g>")  # fmt: skip

    s.append(
        f'<rect x="1090" y="20" width="480" height="196" rx="10" fill="{BOX}" stroke="{EDGE}" stroke-width="1.5"/>'
    )
    s.append(text(1108, 48, "One run", 19, weight=700))
    for i, (name, who, _, _) in enumerate(STAGES, 1):
        y = 58 + (i - 1) * 19
        s.append(f'<rect x="1097" y="{y - 3}" width="466" height="23" rx="6" fill="{TEAL}" fill-opacity="0.13" '
                 f'stroke="{TEAL}" stroke-width="2" opacity="0">{window(at(i, 0.02), at(i, 0.98))}</rect>')  # fmt: skip
        s.append(f'<circle cx="1116" cy="{y + 8.5}" r="8" fill="#2B323C"/>' + text(1116, y + 13, str(i), 11, TEXT, 700, "middle")
                 + text(1132, y + 13, f"{name}: {who}", 13))  # fmt: skip

    for x, y, w, h in PANELS.values():
        s.append(
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="12" fill="{BOX}" fill-opacity="0.35" stroke="{EDGE}" stroke-width="1.5"/>'
        )
    s.append(text(50, 254, "Incident graph", 20, weight=700) + text(50, 272, "build_graph()", 12.5, MUTED, family=MONO))
    s.append(text(955, 254, "Remediation graph", 20, weight=700)
             + text(955, 272, "build_remediation_graph()", 12.5, MUTED, family=MONO))  # fmt: skip

    for name, r in ROUTES.items():
        dash = ' stroke-dasharray="6 5"' if r.dashed else ""
        head = f' marker-end="url(#arrow-{names[r.colour]})"' if r.head else ""
        s.append(f'<path d="{path_with_hops(name, r)}" fill="none" stroke="{r.colour}" stroke-opacity="0.85" '
                 f'stroke-width="2"{dash}{head}/>')  # fmt: skip
    for n in NODES.values():
        s.append(draw_node(n))
    for r in ROUTES.values():
        if r.label:
            lbl, x, y = r.label
            if r.group == "fan":
                w = text_w(lbl, 11.5) + 18
                s.append(f'<rect x="{x - w / 2:.1f}" y="{y + DY - 11}" width="{w:.1f}" height="22" rx="11" fill="{BG}" '
                         f'stroke="{r.colour}" stroke-width="1.3"/>' + text(x, y + DY + 4, lbl, 11.5, TEXT, 500, "middle"))  # fmt: skip
            else:
                anchor = (
                    "middle"
                    if lbl in ("new incident", "plan ready + execute allowed", "loop back", "starts")
                    else "start"
                )
                s.append(text(x, y + DY, lbl, 12.5, VIOLET if r.colour == VIOLET else TEXT, 600, anchor))
    s.append(text(488, 562 + DY, "no branch (SEV4) → finalize", 11.5, MUTED))
    for lines, x, y, anchor in NOTES:
        for i, ln in enumerate(lines):
            s.append(
                text(
                    x, y + i * 17, ln, 12.5 if anchor == "end" else 12, TEXT if anchor == "end" else MUTED, 400, anchor
                )
            )

    # ------------------------------------------------------------------- one SEV1 incident, animated
    R = {k: r.d for k, r in ROUTES.items()}
    a: list[str] = []
    a.append(glow("i_start", TEAL, [(at(1, 0.02), at(1, 0.3))]))
    a.append(dot(R["start_classify"], at(1, 0.1), at(1, 0.3), TEAL))
    a.append(glow("classify", VIOLET, [(at(1, 0.3), at(1, 0.98))]))
    a.append(dot(R["classify_route"], at(2, 0.05), at(2, 0.25), TEAL))
    a.append(glow("route", VIOLET, [(at(2, 0.25), at(2, 0.98))]))
    a.append(dot(R["route_fan"], at(3, 0.02), at(3, 0.15), TEAL))
    a.append(glow("fan_out", TEAL, [(at(3, 0.12), at(3, 0.6))]))
    for k, c in [("fan_alert", CORAL), ("fan_meeting", TEAL), ("fan_trouble", VIOLET), ("fan_caller", CORAL)]:
        a.append(dot(R[k], at(3, 0.2), at(3, 0.6), c, 5.5))
    for k, c in [
        ("alert", CORAL),
        ("meeting_manager", TEAL),
        ("troubleshooting_agent", VIOLET),
        ("caller_agent", CORAL),
    ]:
        a.append(glow(k, c, [(at(3, 0.55), at(8, 0.2))]))
    a.append(dot(R["starts"], at(4, 0.02), at(4, 0.3), VIOLET))
    a.append(glow("r_start", TEAL, [(at(4, 0.25), at(4, 0.45))]))
    a.append(dot(R["r_first"], at(4, 0.3), at(4, 0.42), TEAL, 5))
    a.append(glow("first_step", TEAL, [(at(4, 0.38), at(4, 0.6))]))
    a.append(dot(R["first_plan"], at(4, 0.45), at(4, 0.65), TEAL, 5))
    a.append(glow("plan", VIOLET, [(at(4, 0.62), at(5, 0.15))]))
    a.append(dot(R["plan_ap"], at(5, 0.02), at(5, 0.12), TEAL, 5))
    a.append(glow("after_plan", TEAL, [(at(5, 0.08), at(5, 0.3))]))
    a.append(dot(R["ap_exec"], at(5, 0.12), at(5, 0.35), TEAL, 5))
    a.append(glow("execute", AMBER, [(at(5, 0.32), at(6, 0.1))]))
    a.append(dot(R["exec_ae"], at(6, 0.02), at(6, 0.18), TEAL, 5))
    a.append(glow("after_execute", TEAL, [(at(6, 0.14), at(6, 0.35))]))
    a.append(dot(R["ae_replan"], at(6, 0.2), at(6, 0.4), TEAL, 5))
    a.append(glow("replan", VIOLET, [(at(6, 0.38), at(6, 0.7))]))
    a.append(dot(R["loop"], at(6, 0.6), at(6, 0.95), VIOLET, 5))
    a.append(glow("after_plan", TEAL, [(at(6, 0.9), at(7, 0.2))]))
    a.append(dot(R["ap_exec"], at(7, 0.05), at(7, 0.3), TEAL, 5))
    a.append(glow("execute", AMBER, [(at(7, 0.28), at(7, 0.6))]))
    a.append(dot(R["exec_ae"], at(7, 0.5), at(7, 0.65), TEAL, 5))
    a.append(glow("after_execute", TEAL, [(at(7, 0.62), at(7, 0.8))]))
    a.append(dot(R["ae_end"], at(7, 0.72), at(7, 0.88), TEAL, 5))
    a.append(glow("re_end", TEAL, [(at(7, 0.85), at(7, 0.98))]))
    for k in ("alert", "meeting_manager", "troubleshooting_agent", "caller_agent"):
        a.append(dot(R[f"join_{k}"], at(8, 0.05), at(8, 0.35), TEAL, 5))
    a.append(glow("finalize", VIOLET, [(at(8, 0.32), at(8, 0.75))]))
    a.append(dot(R["finalize_end"], at(8, 0.7), at(8, 0.85), TEAL, 5))
    a.append(glow("i_end", TEAL, [(at(8, 0.82), at(8, 0.98))]))
    s.append("<g>" + "".join(a) + "</g></svg>")
    return "\n".join(s) + "\n"


if __name__ == "__main__":
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(build())
    print(f"wrote {OUT} ({OUT.stat().st_size // 1024} KB, {T:g} s loop)")
