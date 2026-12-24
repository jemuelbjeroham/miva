# ruff: noqa: E501  (SVG markup lines)
"""Builds docs/images/incident-flow.svg: the architecture diagram, animated with one incident flowing through it.

    python docs/diagrams/incident_flow.py

Pure SVG + SMIL (no script, no external fonts or images), so it plays where JavaScript can't: a GitHub README
(<img>), a browser, an IDE preview. Edit the layout (BOXES / chips), the routes (PATHS) or the story (STAGES) here and
run it again; never hand-edit the generated file. One loop = len(STAGES) * STAGE_S seconds.
"""

from __future__ import annotations

from pathlib import Path
from xml.sax.saxutils import escape

OUT = Path(__file__).resolve().parents[1] / "images" / "incident-flow.svg"
W, H = 1600, 900
STAGE_S = 4.0

BG, BOX, EDGE, TEXT, MUTED = "#15181D", "#1E232A", "#3A424D", "#E8EAED", "#9AA3AE"
TEAL, VIOLET, AMBER, CORAL = "#2EC4B6", "#8B7CF6", "#F4B740", "#FF6B5B"
SANS = "Inter, -apple-system, 'Segoe UI', Helvetica, Arial, sans-serif"
MONO = "'JetBrains Mono', 'SF Mono', Menlo, Consolas, monospace"

# ----------------------------------------------------------------------------------------- the story, stage by stage
STAGES = [
    ("Detect", "simulator logs → detectors",
     "A fault on CH-04: side A's contribution feed is lost.", "The simulator's log batches reach MIVA's detectors."),
    ("Triage", "Severity → Router → Planner",
     "Jev rates it SEV1 and routes it to video engineering;", "the planner drafts a plan from runbooks + past incidents."),
    ("Execute", "every tool call via MCP",
     "The executor runs the plan step by step through MCP:", "the dispatcher checks policy, limits and the audit log."),
    ("Approve", "an SRE approves the action",
     "switch_source_input is an action, not a read:", "it waits for an SRE's Approve on the console."),
    ("Bridge", "Google Meet, MIVA joins",
     "SEV1 opens a Google Meet bridge for the team;", "MIVA joins it: listens, speaks and reads shared screens."),
    ("Call", "on-call ladder + MIVA's phone",
     "The caller agent phones the on-call ladder (Twilio);", "MIVA's own calls run via the phone edge and miva-wss."),
    ("Review", "summary → SRE review → Scribe",
     "The bridge ends: transcript → summary → SRE review,", "then the scribe drafts a runbook from what worked."),
    ("Learn", "stored in Neo4j (RAG)",
     "The reviewed incident goes into Neo4j (RAG):", "next time the planner retrieves it and cites what worked."),
]  # fmt: skip
T = len(STAGES) * STAGE_S


def at(stage: int, frac: float = 0.0) -> float:
    """Seconds into the loop: stage n (1-based) plus a fraction of a stage."""
    return (stage - 1 + frac) * STAGE_S


# ----------------------------------------------------------------------------------------- routes (static + motion)
PATHS = {
    "logs": ("M1260,517 H1142", TEAL),
    "mcp": ("M1100,478 V455 H1190 V334 H1218", AMBER),
    "adapters": ("M1415,430 V474", TEAL),
    "rest": ("M175,460 V495 H428", TEAL),
    "wsaudio": ("M322,282 H478", CORAL),
    "voice_mcp": ("M922,282 H1218", AMBER),
    "join": ("M700,222 V192", TEAL),
    "events": ("M880,344 V366 H1000 V476", TEAL),
    "meetrest": ("M1050,476 V159 H922", TEAL),
    "ws": ("M322,634 H345 V418 H558", CORAL),
    "turn": ("M772,418 H788", CORAL),
    "ingest": ("M1142,661 H1298", TEAL),
    "ing_neo": ("M1435,694 V716 H780 V733", TEAL),
    "rag": ("M700,733 V704", VIOLET),
    "redis": ("M537,733 V704", TEAL),
    "cloud": ("M240,757 V806 H928 V793", CORAL),
    "sse": ("M130,757 V832 H1180 V793", CORAL),
    "kafka_listener": ("M1010,763 H1058", TEAL),
    "listener_redis": ("M1120,793 V818 H537 V793", TEAL),
}
LABELS = [  # (text, x, y, colour): pills on the lines
    ("HTTP log batches", 1201, 517, TEAL), ("MCP", 1190, 400, AMBER), ("Adapters", 1415, 452, TEAL),
    ("REST + WS", 300, 495, TEAL), ("WS audio", 400, 282, CORAL), ("MCP (read-only + requests)", 1070, 282, AMBER),
    ("Events · transcript", 1000, 425, TEAL), ("create bridge", 1050, 205, TEAL),
    ("WebSocket · 16 kHz / 24 kHz", 450, 418, CORAL), ("reviewed incidents", 1220, 661, TEAL),
    ("CloudEvents", 420, 806, CORAL), ("SSE live stream", 300, 832, CORAL), ("each event once", 830, 818, TEAL),
]  # fmt: skip


def reverse(d: str) -> str:
    """The same route, walked the other way (only absolute M / H / V commands are used above)."""
    pts, x, y = [], 0.0, 0.0
    for tok in d.split():
        cmd, val = tok[0], tok[1:]
        if cmd == "M":
            x, y = (float(v) for v in val.split(","))
        elif cmd == "H":
            x = float(val)
        elif cmd == "V":
            y = float(val)
        pts.append((x, y))
    pts.reverse()
    return "M" + " L".join(f"{px:g},{py:g}" for px, py in pts)


# ----------------------------------------------------------------------------------------- SMIL helpers
def _kt(*secs: float) -> str:
    return ";".join(f"{min(max(s / T, 0.0), 1.0):.4f}" for s in secs)


def window(start: float, end: float, on: str = "1", off: str = "0", attr: str = "opacity", fade: float = 0.25) -> str:
    """Show (attr = on) between start and end seconds of every loop, off otherwise."""
    fade = min(fade, (end - start) / 3)
    times = _kt(0, start, start + fade, end - fade, end, T)
    values = ";".join([off, off, on, on, off, off])
    return (f'<animate attributeName="{attr}" dur="{T:g}s" repeatCount="indefinite" calcMode="linear" '
            f'keyTimes="{times}" values="{values}"/>')  # fmt: skip


def dot(d: str, start: float, end: float, colour: str, r: float = 6.5) -> str:
    """A glowing token that travels the route between start and end, hidden otherwise."""
    motion = (f'<animateMotion dur="{T:g}s" repeatCount="indefinite" calcMode="linear" path="{d}" '
              f'keyTimes="{_kt(0, start, end, T)}" keyPoints="0;0;1;1"/>')  # fmt: skip
    return (
        f'<g opacity="0">{window(start, end, fade=0.12)}<circle r="{r * 2.2}" fill="{colour}" opacity="0.25" '
        f'filter="url(#blur)"/><circle r="{r}" fill="{colour}"/><circle r="{r / 2.4}" fill="#fff"/>{motion}</g>'
    )


def ambient(d: str, colour: str, dur: float, begin: float = 0.0) -> str:
    """A small, always-running token: traffic that never stops (phone events, console REST)."""
    return (
        f'<circle r="3" fill="{colour}" opacity="0.55"><animateMotion dur="{dur:g}s" begin="{begin:g}s" '
        f'repeatCount="indefinite" path="{d}"/></circle>'
    )


def glow(x: float, y: float, w: float, h: float, colour: str, windows: list[tuple[float, float]], rx: int = 8) -> str:
    out = []
    for s, e in windows:
        out.append(f'<rect x="{x - 3}" y="{y - 3}" width="{w + 6}" height="{h + 6}" rx="{rx + 2}" fill="{colour}" '
                   f'fill-opacity="0.13" stroke="{colour}" stroke-width="2.5" opacity="0">{window(s, e)}</rect>')  # fmt: skip
    return "".join(out)


def rings(cx: float, cy: float, colour: str, start: float, end: float, n: int = 3) -> str:
    step, out = (end - start) / n, []
    for i in range(n):
        s, e = start + i * step, start + (i + 1) * step
        r = (f'<animate attributeName="r" dur="{T:g}s" repeatCount="indefinite" keyTimes="{_kt(0, s, e, T)}" '
             f'values="6;6;34;34"/>')  # fmt: skip
        out.append(
            f'<circle cx="{cx}" cy="{cy}" r="6" fill="none" stroke="{colour}" stroke-width="2" opacity="0">'
            f"{window(s, e, on='0.9', fade=0.05)}{r}</circle>"
        )
    return "".join(out)


# ----------------------------------------------------------------------------------------- drawing helpers
def text(x, y, s, size=14, colour=TEXT, weight=400, anchor="start", family=SANS) -> str:
    return (f'<text x="{x}" y="{y}" font-family="{family}" font-size="{size}" font-weight="{weight}" fill="{colour}" '
            f'text-anchor="{anchor}">{escape(s)}</text>')  # fmt: skip


def box(x, y, w, h, title, mono=None, sub=None, stroke=EDGE, fill=BOX) -> str:
    out = [f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="10" fill="{fill}" stroke="{stroke}" stroke-width="1.5"/>',
           text(x + 16, y + 30, title, 20, weight=700)]  # fmt: skip
    if mono:
        out.append(text(x + 16, y + 50, mono, 12.5, MUTED, family=MONO))
    if sub:
        out.append(text(x + 16, y + (70 if mono else 50), sub, 13.5, MUTED))
    return "".join(out)


def chip(x, y, w, h, lines, colour=EDGE, size=13) -> str:
    lines = [lines] if isinstance(lines, str) else lines
    top = y + h / 2 - (len(lines) - 1) * (size * 0.62) + size * 0.36
    out = [
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="7" fill="#232931" stroke="{colour}" stroke-width="1.4"/>'
    ]
    out += [text(x + w / 2, top + i * size * 1.25, s, size, anchor="middle") for i, s in enumerate(lines)]
    return "".join(out)


def pill(s, cx, cy, colour, size=11.5) -> str:
    w = len(s) * size * 0.56 + 18
    return (f'<rect x="{cx - w / 2:.1f}" y="{cy - 11}" width="{w:.1f}" height="22" rx="11" fill="{BG}" stroke="{colour}" '
            f'stroke-width="1.3"/>' + text(cx, cy + 4, s, size, TEXT, 500, "middle"))  # fmt: skip


# ----------------------------------------------------------------------------------------- the picture
def build() -> str:
    s = []
    s.append(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" role="img" '
             f'aria-label="MIVA architecture, animated: one incident from detection through triage, approval, the '
             f'Google Meet bridge, phone calls, review and learning">')  # fmt: skip
    s.append(f"""<title>MIVA: one incident, end to end</title><defs>
<filter id="blur" x="-1" y="-1" width="3" height="3"><feGaussianBlur stdDeviation="5"/></filter>
<pattern id="grid" width="24" height="24" patternUnits="userSpaceOnUse">
<path d="M24 0H0V24" fill="none" stroke="#FFFFFF" stroke-opacity="0.045" stroke-width="1"/></pattern>
<marker id="arrow-teal" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
<path d="M0,0 L10,5 L0,10 z" fill="{TEAL}"/></marker>
<marker id="arrow-amber" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
<path d="M0,0 L10,5 L0,10 z" fill="{AMBER}"/></marker>
<marker id="arrow-coral" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
<path d="M0,0 L10,5 L0,10 z" fill="{CORAL}"/></marker>
<marker id="arrow-violet" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
<path d="M0,0 L10,5 L0,10 z" fill="{VIOLET}"/></marker>
</defs>
<rect width="{W}" height="{H}" fill="{BG}"/><rect width="{W}" height="{H}" fill="url(#grid)"/>""")
    bars = ["#FFFFFF", "#F2D024", "#1FD3E0", "#2BC253", "#D23BD9", "#E5323B", "#2F5BEA"]
    s += [
        f'<rect x="{i * W / 7:.1f}" y="0" width="{W / 7 + 1:.1f}" height="6" fill="{c}"/>' for i, c in enumerate(bars)
    ]

    # header + "now" caption
    s.append(text(34, 94, "MIVA", 68, weight=800))
    s.append(f'<line x1="222" y1="40" x2="222" y2="104" stroke="{EDGE}" stroke-width="2"/>')
    s.append(text(244, 70, "AI SRE for broadcast control rooms", 30, weight=700))
    s.append(text(244, 99, "One incident, end to end: detect · triage · act · bridge · call · learn", 17, MUTED))
    for i, (name, _, line1, line2) in enumerate(STAGES, 1):
        st, en = at(i, 0.02), at(i, 0.98)
        s.append(f'<g opacity="0">{window(st, en)}'
                 + text(34, 128, f"{i} · {name}", 15, TEAL, 700) + text(34, 148, line1, 14.5)
                 + text(34, 166, line2, 14.5) + "</g>")  # fmt: skip

    # incident flow panel (top right): the step being shown lights up
    s.append(
        f'<rect x="1090" y="20" width="480" height="196" rx="10" fill="{BOX}" stroke="{EDGE}" stroke-width="1.5"/>'
    )
    s.append(text(1108, 48, "Incident flow", 19, weight=700))
    for i, (name, short, _, _) in enumerate(STAGES, 1):
        y = 58 + (i - 1) * 19
        s.append(glow(1100, y, 460, 17, TEAL, [(at(i, 0.02), at(i, 0.98))], rx=4))
        s.append(f'<circle cx="1116" cy="{y + 8.5}" r="8" fill="#2B323C"/>' + text(1116, y + 13, str(i), 11, TEXT, 700,
                 "middle") + text(1132, y + 13, f"{name}: {short}", 13))  # fmt: skip

    # static routes
    for d, colour in PATHS.values():
        name = {TEAL: "teal", AMBER: "amber", CORAL: "coral", VIOLET: "violet"}[colour]
        s.append(f'<path d="{d}" fill="none" stroke="{colour}" stroke-opacity="0.6" stroke-width="1.6" '
                 f'marker-end="url(#arrow-{name})"/>')  # fmt: skip

    # boxes
    s.append(box(30, 180, 290, 280, "MIVA UI", "apps/ui", "SRE console + operator console"))
    for i, row in enumerate(["Multiview wall", "Push-to-talk + chat", "Approvals", "Widgets"]):
        s.append(chip(44, 262 + i * 48, 262, 38, row, size=14))
    s.append(box(30, 520, 290, 235, "Phone edge VM", "apps/phone-edge", "Debian VM · Bluetooth HFP"))
    s.append(chip(44, 598, 262, 72, ["Call audio: bluez_input → miva_in", "→ miva-phone-audio", "bluez_output ← miva_out"],
                  size=12.5))  # fmt: skip
    s.append(chip(44, 684, 262, 48, "Event outbox → Relay", size=13.5))
    s.append(box(500, 128, 420, 62, "Google Meet", sub="voice agent joins via headless Chrome"))
    s.append(box(480, 222, 440, 120, "MIVA Voice Agent", "apps/voice-agent", "Gemini Live"))
    for x, w, label in [(588, 96, "Barge-in"), (694, 100, "Diarization"), (804, 106, "Screen frames")]:
        s.append(chip(x, 300, w, 28, label, size=12.5))
    s.append(box(560, 385, 210, 66, "miva-wss", sub="caller agent · Gemini Live"))
    s.append(box(790, 392, 140, 52, "miva-turn", sub="VAD + Smart Turn"))
    s.append(box(430, 478, 710, 224, "MIVA Backend", "apps/backend"))
    s.append(chip(448, 548, 124, 62, ["Ingest +", "detectors"], size=14))
    s.append(f'<rect x="588" y="526" width="534" height="94" rx="9" fill="none" stroke="{VIOLET}" stroke-width="1.5"/>')
    s.append(text(855, 546, "graph.py (LangGraph)", 13, MUTED, anchor="middle", family=MONO))
    pipeline = [(600, 118, ["Severity", "(Jev)"]), (730, 118, ["Router", "(Jev)"]),
                (860, 134, ["Planner", "(Gemini + RAG)"]), (1006, 104, ["Executor", "(Gemini)"])]  # fmt: skip
    for x, w, label in pipeline:
        s.append(chip(x, 558, w, 50, label, VIOLET, 13))
    for x in (718, 848, 994):
        s.append(f'<path d="M{x},583 H{x + 12}" stroke="{VIOLET}" stroke-width="1.6" marker-end="url(#arrow-violet)"/>')
    bottom = [(448, 160, ["Scribe", "(learning loop)"]), (618, 170, ["RAG", "(Neo4j vectors + graph)"]),
              (798, 160, ["Meet REST", "(bridges, transcripts)"]), (968, 160, ["Caller agent", "→ Twilio"])]  # fmt: skip
    for x, w, label in bottom:
        s.append(chip(x, 636, w, 50, label, size=12.5))
    s.append(box(1220, 238, 350, 192, "MIVA MCP Server", "apps/mcp-server"))
    s.append(f'<rect x="1236" y="296" width="318" height="78" rx="8" fill="none" stroke="{AMBER}" stroke-width="1.5"/>')
    s.append(text(1252, 318, "Dispatcher: policy · approvals · kill switch", 13.5, weight=600))
    s.append(chip(1256, 334, 130, 28, "Limits", AMBER) + chip(1404, 334, 130, 28, "Audit", AMBER))
    s.append(chip(1236, 384, 318, 34, "Adapters: simulator · pager · Meet · ticketing · phone", TEAL, 12))
    s.append(box(1260, 476, 310, 82, "Broadcast Simulator", "sim/broadcast-simulator"))
    s += [f'<rect x="{1500 + i * 8}" y="498" width="8" height="34" fill="{c}"/>' for i, c in enumerate(bars)]
    s.append(box(1300, 604, 270, 88, "Ingestion service", "apps/ingestion", "documents + past incidents → Neo4j"))
    for x, w, title, sub in [(452, 170, "Redis", "live incident state"), (640, 190, "Neo4j", "history + knowledge (RAG)"),
                             (848, 160, "Kafka", "phone events"), (1060, 240, "Phone events listener",
                             "each event once → Redis")]:  # fmt: skip
        s.append(f'<rect x="{x}" y="735" width="{w}" height="56" rx="9" fill="{BOX}" stroke="{EDGE}" stroke-width="1.5"/>'
                 + text(x + 14, 758, title, 15, weight=700) + text(x + 14, 778, sub, 12.5, MUTED))  # fmt: skip

    for label, x, y, colour in LABELS:
        s.append(pill(label, x, y, colour))

    # footer
    s.append(f'<rect x="30" y="848" width="1540" height="40" rx="9" fill="{BOX}" stroke="{EDGE}" stroke-width="1.5"/>')
    s.append(text(48, 874, "Tech stack", 16, weight=700))
    x = 160
    for name in ["Python", "FastAPI", "LangGraph", "Gemini", "Jev (TypeSafe)", "Neo4j", "Redis", "Kafka", "Docker",
                 "Cloud Run", "Google Meet", "Twilio"]:  # fmt: skip
        w = len(name) * 7.6 + 26
        s.append(f'<rect x="{x}" y="856" width="{w:.1f}" height="24" rx="12" fill="none" stroke="{EDGE}" stroke-width="1.3"/>'
                 + text(x + w / 2, 872, name, 12.5, TEXT, 500, "middle"))  # fmt: skip
        x += w + 10

    # ------------------------------------------------------------------- the incident, animated
    P = {k: d for k, (d, _) in PATHS.items()}
    s.append(
        f"<g>{
            ''.join(
                ambient(P[k], c, dur, b)
                for k, c, dur, b in [
                    ('cloud', CORAL, 4.5, 0),
                    ('sse', CORAL, 5.5, 1.2),
                    ('kafka_listener', TEAL, 1.6, 0.4),
                    ('listener_redis', TEAL, 5.0, 2.0),
                    ('rest', TEAL, 3.2, 0.6),
                ]
            )
        }</g>"
    )
    a = []
    # 1 detect
    a.append(glow(1260, 476, 310, 82, TEAL, [(at(1, 0.02), at(1, 0.6))], 10))
    a.append(dot(P["logs"], at(1, 0.15), at(1, 0.55), TEAL))
    a.append(glow(448, 548, 124, 62, TEAL, [(at(1, 0.5), at(2, 0.1))], 7))
    # 2 triage: Severity -> Router -> Planner (+ RAG)
    for i, (x, w, _) in enumerate(pipeline[:3]):
        a.append(glow(x, 558, w, 50, VIOLET, [(at(2, 0.05 + i * 0.3), at(2, 0.4 + i * 0.3))], 7))
    a.append(glow(618, 636, 170, 50, VIOLET, [(at(2, 0.65), at(2, 0.98))], 7))
    # 3 execute through MCP
    a.append(glow(1006, 558, 104, 50, VIOLET, [(at(3, 0.02), at(3, 0.4))], 7))
    a.append(dot(P["mcp"], at(3, 0.1), at(3, 0.45), AMBER))
    a.append(glow(1236, 296, 318, 78, AMBER, [(at(3, 0.4), at(3, 0.98))], 8))
    a.append(dot(P["adapters"], at(3, 0.6), at(3, 0.8), TEAL))
    a.append(glow(1260, 476, 310, 82, TEAL, [(at(3, 0.75), at(3, 0.98))], 10))
    # 4 approve on the console
    a.append(dot(reverse(P["rest"]), at(4, 0.05), at(4, 0.4), AMBER))
    a.append(glow(44, 358, 262, 38, AMBER, [(at(4, 0.35), at(4, 0.98))], 7))
    a.append(dot(P["rest"], at(4, 0.6), at(4, 0.92), AMBER))
    # 5 bridge on Google Meet
    a.append(glow(798, 636, 160, 50, TEAL, [(at(5, 0.02), at(5, 0.4))], 7))
    a.append(dot(P["meetrest"], at(5, 0.08), at(5, 0.45), TEAL))
    a.append(glow(500, 128, 420, 62, TEAL, [(at(5, 0.4), at(5, 0.98))], 10))
    a.append(glow(480, 222, 440, 120, TEAL, [(at(5, 0.5), at(5, 0.98))], 10))
    a.append(dot(P["join"], at(5, 0.55), at(5, 0.75), TEAL, 5))
    a.append(dot(P["wsaudio"], at(5, 0.6), at(5, 0.95), CORAL, 5))
    # 6 phone calls
    a.append(glow(968, 636, 160, 50, CORAL, [(at(6, 0.02), at(6, 0.98))], 7))
    a.append(rings(1110, 661, CORAL, at(6, 0.05), at(6, 0.95)))
    a.append(glow(44, 598, 262, 72, CORAL, [(at(6, 0.3), at(6, 0.98))], 7))
    a.append(dot(P["ws"], at(6, 0.35), at(6, 0.65), CORAL, 5))
    a.append(dot(reverse(P["ws"]), at(6, 0.65), at(6, 0.95), CORAL, 5))
    a.append(glow(560, 385, 210, 66, CORAL, [(at(6, 0.55), at(6, 0.98))], 10))
    a.append(glow(790, 392, 140, 52, CORAL, [(at(6, 0.6), at(6, 0.98))], 10))
    # 7 review: transcript -> summary -> scribe
    a.append(glow(480, 222, 440, 120, TEAL, [(at(7, 0.02), at(7, 0.3))], 10))
    a.append(dot(P["events"], at(7, 0.05), at(7, 0.4), TEAL))
    a.append(dot(reverse(P["rest"]), at(7, 0.4), at(7, 0.6), AMBER, 5))
    a.append(glow(44, 358, 262, 38, AMBER, [(at(7, 0.5), at(7, 0.75))], 7))
    a.append(glow(448, 636, 160, 50, TEAL, [(at(7, 0.65), at(7, 0.98))], 7))
    # 8 learn: ingestion -> Neo4j -> the next plan
    a.append(dot(P["ingest"], at(8, 0.02), at(8, 0.25), TEAL))
    a.append(glow(1300, 604, 270, 88, TEAL, [(at(8, 0.15), at(8, 0.5))], 10))
    a.append(dot(P["ing_neo"], at(8, 0.3), at(8, 0.55), TEAL))
    a.append(glow(640, 735, 190, 56, VIOLET, [(at(8, 0.5), at(8, 0.98))], 9))
    a.append(dot(P["rag"], at(8, 0.6), at(8, 0.75), VIOLET))
    a.append(glow(618, 636, 170, 50, VIOLET, [(at(8, 0.7), at(8, 0.98))], 7))
    a.append(glow(860, 558, 134, 50, VIOLET, [(at(8, 0.78), at(8, 0.98))], 7))
    s.append("<g>" + "".join(a) + "</g></svg>")
    return "\n".join(s) + "\n"


if __name__ == "__main__":
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(build())
    print(f"wrote {OUT} ({OUT.stat().st_size // 1024} KB, {T:g} s loop)")
