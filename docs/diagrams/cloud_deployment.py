# ruff: noqa: E501  (SVG markup lines)
"""Builds docs/images/cloud-deployment.svg: how MIVA is deployed on Google Cloud, animated step by step.

    python docs/diagrams/cloud_deployment.py

The same look and the same drawing helpers as docs/diagrams/incident_flow.py (pure SVG + SMIL, plays in a GitHub
README). Every arrow is a straight run between two boxes, built from the boxes' own coordinates, and `check()`
refuses to write the file if an arrow misses its box edge, runs through another box, or a label overflows its box.
Edit the layout (BOXES), the routes (ARROWS) or the story (STAGES) here and run it again; never hand-edit the SVG.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from incident_flow import (  # noqa: E402  (the shared palette and drawing helpers)
    AMBER,
    BG,
    BOX,
    CORAL,
    EDGE,
    MONO,
    MUTED,
    TEAL,
    TEXT,
    VIOLET,
    box,
    chip,
    pill,
    text,
)

OUT = Path(__file__).resolve().parents[1] / "images" / "cloud-deployment.svg"
W, H = 1600, 900
STAGE_S = 4.0
BLUE = "#4C8DF6"

# ----------------------------------------------------------------------------------------- the story, stage by stage
STAGES = [
    ("Provision", "make infra-apply → Terraform",
     "Terraform builds the platform: VPC, Cloud NAT, GKE Autopilot,", "Memorystore, Secret Manager, Artifact Registry, the edge, IAM."),
    ("Secrets", "make gke-secrets → Secret Manager",
     "The .env keys fill the empty Secret Manager secrets (never printed);", "each one is readable only by the workloads that use it."),
    ("Build", "make gke-images → Cloud Build",
     "Cloud Build builds the seven images from the source;", "Artifact Registry keeps them, tagged with the git sha."),
    ("Deploy", "make gke-deploy → Helm",
     "Helm installs the chart: pods pull their images and mount", "their secrets as files; one-off jobs seed Neo4j."),
    ("Serve", "browser → Cloud Armor → Gateway",
     "The consoles come in over HTTPS: Cloud Armor, then TLS 1.2+,", "then HTTPRoutes to the UI, backend, voice agent and wall video."),
    ("Run", "pods ↔ Redis · Neo4j · MCP",
     "Live incident state in Memorystore (private IP, TLS), history in", "Neo4j; every tool call goes through the MCP server."),
    ("Reach out", "Cloud NAT → Gemini · OpenAI · Jev · Meet",
     "Private nodes reach the internet only through Cloud NAT's", "static IP: Gemini, OpenAI, Jev, Google Meet + Calendar, Chat."),
    ("Watch", "Cloud Monitoring · make gke-down",
     "Alerts on restarts, Redis memory and uptime; a billing budget;", "meeting keyframes in a private bucket. gke-down removes it all."),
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
    return (f'<g opacity="0">{window(start, end, fade=0.12)}<circle r="{r * 2.2}" fill="{colour}" opacity="0.25" '
            f'filter="url(#blur)"/><circle r="{r}" fill="{colour}"/><circle r="{r / 2.4}" fill="#fff"/>{motion}</g>')  # fmt: skip


def ambient(d: str, colour: str, dur: float, begin: float = 0.0) -> str:
    return (f'<circle r="3" fill="{colour}" opacity="0.55"><animateMotion dur="{dur:g}s" begin="{begin:g}s" '
            f'repeatCount="indefinite" path="{d}"/></circle>')  # fmt: skip


# ----------------------------------------------------------------------------------------- layout
@dataclass(frozen=True)
class Box:
    x: float
    y: float
    w: float
    h: float
    frame: bool = False  # a container (project, VPC, cluster, namespace): arrows may cross its border

    @property
    def r(self) -> float:
        return self.x + self.w

    @property
    def b(self) -> float:
        return self.y + self.h


# Columns: laptop (30-290) | Google Cloud project (310-1290: build + config 330-560, VPC 580-1270) | internet (1310-1570).
# Rows line up on purpose: each make target sits level with what it drives, so every arrow is one straight run.
BOXES: dict[str, Box] = {
    "laptop": Box(30, 228, 260, 602, frame=True),
    "mk_infra": Box(44, 274, 232, 36),
    "mk_secrets": Box(44, 382, 232, 36),
    "mk_images": Box(44, 472, 232, 36),
    "mk_deploy": Box(44, 607, 232, 36),
    "project": Box(310, 228, 980, 602, frame=True),
    "tfstate": Box(330, 262, 230, 60),
    "secrets": Box(330, 360, 230, 80),
    "build": Box(330, 460, 230, 60),
    "registry": Box(330, 540, 230, 60),
    "monitoring": Box(330, 650, 230, 80),
    "media": Box(330, 750, 230, 60),
    "edge": Box(580, 255, 690, 60),
    "vpc": Box(580, 350, 690, 472, frame=True),
    "gke": Box(595, 378, 470, 432, frame=True),
    "ns_miva": Box(610, 440, 440, 216, frame=True),
    "ns_sim": Box(610, 666, 440, 76, frame=True),
    "redis": Box(1085, 470, 170, 80),
    "nat": Box(1085, 640, 170, 80),
    "browser": Box(1310, 255, 260, 60),
    "internet": Box(1310, 380, 260, 430),
}
PODS = [  # (key, title, sub): three columns x three rows inside namespace miva
    ("ui", "ui", "consoles · nginx"), ("backend", "backend", "FastAPI hub"), ("voice", "voice-agent", "voice + chat"),
    ("mcp", "mcp-server", "the tool gate"), ("ingestion", "ingestion", "knowledge → Neo4j"), ("meetbot", "meet-bot", "joins Meet"),
    ("neo4j", "neo4j", "graph + vectors"), ("graphinit", "graph-init", "Job · schema"), ("seed", "seed-knowledge", "Job · runbooks"),
]  # fmt: skip
for i, (key, _, _) in enumerate(PODS):
    BOXES[key] = Box(625 + (i % 3) * 142, 470 + (i // 3) * 60, 132, 50)
BOXES["simulator"] = Box(767, 679, 274, 50)
EXTERNAL = [  # chips in the internet box
    ("gemini", "Gemini API", "Live voice · text · embeddings"), ("openai", "OpenAI", "console chat · troubleshooting"),
    ("jev", "TypeSafe Jev", "severity · routing"), ("meet", "Google Meet + Calendar", "bridges · invites"),
    ("chat", "Google Chat", "alert webhook"),
]  # fmt: skip
for i, (key, _, _) in enumerate(EXTERNAL):
    BOXES[key] = Box(1326, 446 + i * 70, 228, 58)


@dataclass(frozen=True)
class Arrow:
    src: str
    dst: str
    at: float  # the shared y (horizontal arrow) or x (vertical arrow)
    vertical: bool = False
    colour: str = TEAL

    def ends(self) -> tuple[tuple[float, float], tuple[float, float]]:
        a, b = BOXES[self.src], BOXES[self.dst]
        if self.vertical:
            return ((self.at, a.b), (self.at, b.y)) if a.b <= b.y else ((self.at, a.y), (self.at, b.b))
        return ((a.r, self.at), (b.x, self.at)) if a.r <= b.x else ((a.x, self.at), (b.r, self.at))

    @property
    def d(self) -> str:
        (x1, y1), (x2, y2) = self.ends()
        return f"M{x1:g},{y1:g} L{x2:g},{y2:g}"


ARROWS: dict[str, Arrow] = {
    "infra": Arrow("mk_infra", "tfstate", 292, colour=AMBER),
    "secrets": Arrow("mk_secrets", "secrets", 400, colour=AMBER),
    "images": Arrow("mk_images", "build", 490, colour=AMBER),
    "push": Arrow("build", "registry", 445, vertical=True),
    "deploy": Arrow("mk_deploy", "gke", 625, colour=AMBER),
    "mount": Arrow("secrets", "gke", 400, colour=VIOLET),
    "pull": Arrow("registry", "gke", 570),
    "browser": Arrow("browser", "edge", 285, colour=CORAL),
    "routes": Arrow("edge", "ns_miva", 980, vertical=True, colour=CORAL),
    "redis": Arrow("gke", "redis", 510),
    "egress": Arrow("gke", "nat", 680, colour=BLUE),
    "internet": Arrow("nat", "internet", 680, colour=BLUE),
    "metrics": Arrow("gke", "monitoring", 690, colour=VIOLET),
    "media": Arrow("gke", "media", 780),
}
LABELS = [("HTTPRoutes  /  ·  /api  ·  /voice  ·  /chat  ·  /live", 790, 333, CORAL)]  # beside its arrow, not on it


# ----------------------------------------------------------------------------------------- the layout checks
def text_w(s: str, size: float, mono: bool = False) -> float:
    return len(s) * size * (0.61 if mono else 0.56)


def _inside(px: float, py: float, b: Box) -> bool:
    return b.x < px < b.r and b.y < py < b.b


def check() -> None:
    """Every arrow starts and ends on its boxes' edges and runs through no other solid box."""
    for name, a in ARROWS.items():
        s, t = BOXES[a.src], BOXES[a.dst]
        lo, hi = (s.x, s.r) if a.vertical else (s.y, s.b)
        lo2, hi2 = (t.x, t.r) if a.vertical else (t.y, t.b)
        assert lo < a.at < hi and lo2 < a.at < hi2, f"arrow {name}: {a.at} is not level with both boxes"
        (x1, y1), (x2, y2) = a.ends()
        assert abs(x2 - x1) + abs(y2 - y1) >= 18, f"arrow {name} is too short to read"
        n = 200
        for k in range(1, n):
            px, py = x1 + (x2 - x1) * k / n, y1 + (y2 - y1) * k / n
            for key, b in BOXES.items():
                if b.frame or key in (a.src, a.dst):
                    continue
                assert not _inside(px, py, b), f"arrow {name} runs through box {key}"
    for key, title, sub in PODS + EXTERNAL:
        b = BOXES[key]
        assert text_w(title, 14) <= b.w - 16 and text_w(sub, 11.5) <= b.w - 16, f"{key}: label overflows"


# ----------------------------------------------------------------------------------------- drawing
def card(key: str, title: str, sub: str, colour: str = EDGE) -> str:
    b = BOXES[key]
    return (f'<rect x="{b.x}" y="{b.y}" width="{b.w}" height="{b.h}" rx="7" fill="#232931" stroke="{colour}" '
            f'stroke-width="1.4"/>' + text(b.x + 12, b.y + 21, title, 14, weight=700)
            + text(b.x + 12, b.y + 39, sub, 11.5, MUTED))  # fmt: skip


def frame(key: str, label: str, colour: str, dash: str = "") -> str:
    b = BOXES[key]
    d = f' stroke-dasharray="{dash}"' if dash else ""
    return (f'<rect x="{b.x}" y="{b.y}" width="{b.w}" height="{b.h}" rx="12" fill="{colour}" fill-opacity="0.035" '
            f'stroke="{colour}" stroke-opacity="0.7" stroke-width="1.5"{d}/>')  # fmt: skip


def glow(key: str, colour: str, windows: list[tuple[float, float]], rx: int = 8) -> str:
    b, out = BOXES[key], []
    for s, e in windows:
        out.append(f'<rect x="{b.x - 3}" y="{b.y - 3}" width="{b.w + 6}" height="{b.h + 6}" rx="{rx + 2}" '
                   f'fill="{colour}" fill-opacity="0.13" stroke="{colour}" stroke-width="2.5" opacity="0">'
                   f'{window(s, e)}</rect>')  # fmt: skip
    return "".join(out)


def build() -> str:
    check()
    s = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" role="img" '
         f'aria-label="MIVA on Google Cloud, animated: Terraform provisions the platform, secrets go to Secret '
         f'Manager, Cloud Build builds the images, Helm deploys them to GKE Autopilot, consoles come in through '
         f'Cloud Armor and the Gateway, pods reach Gemini, OpenAI, Jev and Google Meet through Cloud NAT">']  # fmt: skip
    markers = "".join(
        f'<marker id="arrow-{n}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
        f'orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="{c}"/></marker>'
        for n, c in [("teal", TEAL), ("amber", AMBER), ("coral", CORAL), ("violet", VIOLET), ("blue", BLUE)]
    )
    s.append(f"""<title>MIVA on Google Cloud: how it is deployed</title><defs>
<filter id="blur" x="-1" y="-1" width="3" height="3"><feGaussianBlur stdDeviation="5"/></filter>
<pattern id="grid" width="24" height="24" patternUnits="userSpaceOnUse">
<path d="M24 0H0V24" fill="none" stroke="#FFFFFF" stroke-opacity="0.045" stroke-width="1"/></pattern>{markers}</defs>
<rect width="{W}" height="{H}" fill="{BG}"/><rect width="{W}" height="{H}" fill="url(#grid)"/>""")
    bars = ["#FFFFFF", "#F2D024", "#1FD3E0", "#2BC253", "#D23BD9", "#E5323B", "#2F5BEA"]
    s += [
        f'<rect x="{i * W / 7:.1f}" y="0" width="{W / 7 + 1:.1f}" height="6" fill="{c}"/>' for i, c in enumerate(bars)
    ]

    # header + the caption of the step being shown
    s.append(text(34, 94, "MIVA", 68, weight=800))
    s.append(f'<line x1="222" y1="40" x2="222" y2="104" stroke="{EDGE}" stroke-width="2"/>')
    s.append(text(244, 70, "Deployed on Google Cloud", 30, weight=700))
    s.append(text(244, 99, "Terraform builds the platform · Cloud Build the images · Helm the workloads", 17, MUTED))
    for i, (name, _, line1, line2) in enumerate(STAGES, 1):
        s.append(f'<g opacity="0">{window(at(i, 0.02), at(i, 0.98))}' + text(34, 140, f"{i} · {name}", 15, TEAL, 700)
                 + text(34, 162, line1, 14.5) + text(34, 182, line2, 14.5) + "</g>")  # fmt: skip

    # the steps panel (top right)
    s.append(
        f'<rect x="1090" y="20" width="480" height="196" rx="10" fill="{BOX}" stroke="{EDGE}" stroke-width="1.5"/>'
    )
    s.append(text(1108, 48, "Deployment flow", 19, weight=700))
    for i, (name, short, _, _) in enumerate(STAGES, 1):
        y = 58 + (i - 1) * 19
        s.append(f'<rect x="1097" y="{y - 3}" width="466" height="23" rx="6" fill="{TEAL}" fill-opacity="0.13" '
                 f'stroke="{TEAL}" stroke-width="2" opacity="0">{window(at(i, 0.02), at(i, 0.98))}</rect>')  # fmt: skip
        s.append(f'<circle cx="1116" cy="{y + 8.5}" r="8" fill="#2B323C"/>' + text(1116, y + 13, str(i), 11, TEXT, 700, "middle")
                 + text(1132, y + 13, f"{name}: {short}", 13))  # fmt: skip

    # containers
    s.append(frame("project", "", BLUE))
    s.append(text(326, 250, "Google Cloud project · one region · infra/terraform", 14, MUTED, 600))
    s.append(frame("vpc", "", TEAL, "5 4"))
    s.append(text(1254, 371, "VPC · private nodes · private services access", 12.5, MUTED, anchor="end"))
    s.append(frame("gke", "", VIOLET))
    s.append(text(611, 404, "GKE Autopilot", 20, weight=700))
    s.append(text(611, 424, "Spot · Workload Identity · CSI secrets", 12.5, MUTED, family=MONO))
    s.append(frame("ns_miva", "", EDGE))
    s.append(text(626, 460, "namespace miva", 12.5, MUTED, family=MONO))
    s.append(frame("ns_sim", "", EDGE))
    s.append(text(626, 698, "namespace sim", 12.5, MUTED, family=MONO))
    s.append(text(626, 716, "(not MIVA)", 12.5, MUTED))
    s.append(text(611, 773, "Helm chart deploy/helm/miva · NetworkPolicies, deny by default", 12.5, MUTED))
    s.append(text(611, 793, "every pod non-root, read-only root filesystem, its own service account", 12.5, MUTED))

    # static routes
    names = {TEAL: "teal", AMBER: "amber", CORAL: "coral", VIOLET: "violet", BLUE: "blue"}
    for a in ARROWS.values():
        s.append(f'<path d="{a.d}" fill="none" stroke="{a.colour}" stroke-opacity="0.7" stroke-width="1.8" '
                 f'marker-end="url(#arrow-{names[a.colour]})"/>')  # fmt: skip

    # the laptop
    lb = BOXES["laptop"]
    s.append(box(lb.x, lb.y, lb.w, lb.h, "Your laptop"))
    s.append(text(48, 820, "gcloud · kubectl · helm", 12.5, MUTED, family=MONO))
    for key, label in [("mk_infra", "make infra-apply"), ("mk_secrets", "make gke-secrets"),
                       ("mk_images", "make gke-images"), ("mk_deploy", "make gke-deploy")]:  # fmt: skip
        b = BOXES[key]
        s.append(chip(b.x, b.y, b.w, b.h, label, AMBER, 13.5))
    s.append(text(48, 682, "kubectl port-forward", 13, MUTED, family=MONO))
    s.append(text(48, 700, "signs the Meet bot in (noVNC)", 13, MUTED))
    s.append(text(48, 734, "make gke-chaos", 13, MUTED, family=MONO))
    s.append(text(48, 752, "faults for the demo", 13, MUTED))
    s.append(text(48, 786, "make gke-down: stop paying", 13, CORAL, 600))

    # build + config column
    for key, title, mono, sub in [
        ("tfstate", "Terraform state", "GCS · versioned", None),
        ("secrets", "Secret Manager", "created empty", "files in the pods via CSI"),
        ("build", "Cloud Build", "7 images per tag", None),
        ("registry", "Artifact Registry", "tag = git sha · scanned", None),
        ("monitoring", "Cloud Monitoring", "restarts · Redis · uptime", "billing budget"),
        ("media", "Media bucket", "keyframes · transcripts", None),
    ]:
        b = BOXES[key]
        s.append(box(b.x, b.y, b.w, b.h, title, mono, sub))

    # the edge
    e = BOXES["edge"]
    s.append(box(e.x, e.y, e.w, e.h, "HTTPS load balancer", "GKE Gateway · global"))
    for i, label in enumerate(["Cloud Armor", "Managed TLS cert", "Static IP"]):
        s.append(chip(860 + i * 136, 270, 126, 30, label, CORAL, 12.5))

    # pods + managed services in the VPC
    for key, title, sub in PODS:
        colour = VIOLET if key in ("graphinit", "seed") else EDGE
        s.append(card(key, title, sub, colour))
    s.append(card("simulator", "simulator", "broadcast estate · 14 HLS feeds"))
    r, n = BOXES["redis"], BOXES["nat"]
    s.append(box(r.x, r.y, r.w, r.h, "Memorystore", "Redis · AUTH + TLS", "live incident state"))
    s.append(box(n.x, n.y, n.w, n.h, "Cloud NAT", "one static IP", "the only way out"))

    # the internet side
    b = BOXES["browser"]
    s.append(box(b.x, b.y, b.w, b.h, "Browser", "SRE + operator consoles"))
    i = BOXES["internet"]
    s.append(box(i.x, i.y, i.w, i.h, "Outside Google Cloud", "HTTPS from the NAT IP"))
    for key, title, sub in EXTERNAL:
        s.append(card(key, title, sub, BLUE))

    for label, x, y, colour in LABELS:
        s.append(pill(label, x, y, colour))

    # footer
    s.append(f'<rect x="30" y="848" width="1540" height="40" rx="9" fill="{BOX}" stroke="{EDGE}" stroke-width="1.5"/>')
    s.append(text(48, 874, "On GCP", 16, weight=700))
    x = 128
    for name in ["Terraform", "GKE Autopilot", "Helm", "Cloud Build", "Artifact Registry", "Secret Manager",
                 "Memorystore", "Cloud Armor", "Certificate Manager", "Cloud NAT", "Workload Identity", "Monitoring"]:  # fmt: skip
        w = len(name) * 7.3 + 20
        s.append(f'<rect x="{x}" y="856" width="{w:.1f}" height="24" rx="12" fill="none" stroke="{EDGE}" '
                 f'stroke-width="1.3"/>' + text(x + w / 2, 872, name, 12.5, TEXT, 500, "middle"))  # fmt: skip
        x += w + 7
    assert x <= 1570, f"footer overflows ({x:.0f})"

    # ------------------------------------------------------------------- the deployment, animated
    P = {k: a.d for k, a in ARROWS.items()}
    s.append("<g>" + "".join([
        ambient(P["browser"], CORAL, 2.2, 0.3), ambient(P["routes"], CORAL, 1.6, 0.9),
        ambient(P["redis"], TEAL, 1.4, 0.2), ambient(P["egress"], BLUE, 1.5, 0.6), ambient(P["internet"], BLUE, 1.5, 1.4),
    ]) + "</g>")  # fmt: skip
    a: list[str] = []
    # 1 provision
    a.append(glow("mk_infra", AMBER, [(at(1, 0.02), at(1, 0.98))], 7))
    a.append(dot(P["infra"], at(1, 0.05), at(1, 0.3), AMBER))
    a.append(glow("tfstate", AMBER, [(at(1, 0.25), at(1, 0.98))], 10))
    for k, key in enumerate(["vpc", "gke", "redis", "nat", "edge", "secrets", "registry"]):
        a.append(glow(key, TEAL, [(at(1, 0.3 + k * 0.08), at(1, 0.98))], 12 if key in ("vpc", "gke") else 10))
    # 2 secrets
    a.append(glow("mk_secrets", AMBER, [(at(2, 0.02), at(2, 0.98))], 7))
    a.append(dot(P["secrets"], at(2, 0.08), at(2, 0.45), AMBER))
    a.append(glow("secrets", VIOLET, [(at(2, 0.4), at(2, 0.98))], 10))
    # 3 build
    a.append(glow("mk_images", AMBER, [(at(3, 0.02), at(3, 0.98))], 7))
    a.append(dot(P["images"], at(3, 0.05), at(3, 0.35), AMBER))
    a.append(glow("build", TEAL, [(at(3, 0.3), at(3, 0.75))], 10))
    a.append(dot(P["push"], at(3, 0.55), at(3, 0.75), TEAL))
    a.append(glow("registry", TEAL, [(at(3, 0.7), at(3, 0.98))], 10))
    # 4 deploy
    a.append(glow("mk_deploy", AMBER, [(at(4, 0.02), at(4, 0.98))], 7))
    a.append(dot(P["deploy"], at(4, 0.05), at(4, 0.35), AMBER))
    a.append(glow("gke", VIOLET, [(at(4, 0.3), at(4, 0.98))], 12))
    a.append(dot(P["pull"], at(4, 0.35), at(4, 0.6), TEAL))
    a.append(dot(P["mount"], at(4, 0.4), at(4, 0.65), VIOLET))
    for k, (key, _, _) in enumerate(PODS[:6]):
        a.append(glow(key, TEAL, [(at(4, 0.55 + k * 0.04), at(4, 0.98))], 7))
    a.append(glow("graphinit", VIOLET, [(at(4, 0.6), at(4, 0.98))], 7))
    a.append(glow("seed", VIOLET, [(at(4, 0.7), at(4, 0.98))], 7))
    a.append(glow("simulator", TEAL, [(at(4, 0.75), at(4, 0.98))], 7))
    # 5 serve
    a.append(glow("browser", CORAL, [(at(5, 0.02), at(5, 0.4))], 10))
    a.append(dot(P["browser"], at(5, 0.08), at(5, 0.3), CORAL))
    a.append(glow("edge", CORAL, [(at(5, 0.25), at(5, 0.7))], 10))
    a.append(dot(P["routes"], at(5, 0.45), at(5, 0.65), CORAL))
    for k, key in enumerate(["ui", "backend", "voice", "simulator"]):
        a.append(glow(key, CORAL, [(at(5, 0.62 + k * 0.06), at(5, 0.98))], 7))
    # 6 run
    a.append(glow("backend", TEAL, [(at(6, 0.02), at(6, 0.98))], 7))
    a.append(dot(P["redis"], at(6, 0.1), at(6, 0.3), TEAL))
    a.append(glow("redis", TEAL, [(at(6, 0.25), at(6, 0.98))], 10))
    a.append(glow("neo4j", VIOLET, [(at(6, 0.4), at(6, 0.98))], 7))
    a.append(glow("mcp", AMBER, [(at(6, 0.55), at(6, 0.98))], 7))
    a.append(glow("simulator", AMBER, [(at(6, 0.7), at(6, 0.98))], 7))
    # 7 reach out
    a.append(glow("meetbot", BLUE, [(at(7, 0.02), at(7, 0.98))], 7))
    a.append(dot(P["egress"], at(7, 0.08), at(7, 0.3), BLUE))
    a.append(glow("nat", BLUE, [(at(7, 0.25), at(7, 0.98))], 10))
    a.append(dot(P["internet"], at(7, 0.35), at(7, 0.55), BLUE))
    for k, (key, _, _) in enumerate(EXTERNAL):
        a.append(glow(key, BLUE, [(at(7, 0.5 + k * 0.08), at(7, 0.98))], 7))
    # 8 watch
    a.append(dot(P["metrics"], at(8, 0.05), at(8, 0.3), VIOLET))
    a.append(glow("monitoring", VIOLET, [(at(8, 0.25), at(8, 0.98))], 10))
    a.append(dot(P["media"], at(8, 0.4), at(8, 0.65), TEAL))
    a.append(glow("media", TEAL, [(at(8, 0.6), at(8, 0.98))], 10))
    s.append("<g>" + "".join(a) + "</g></svg>")
    return "\n".join(s) + "\n"


if __name__ == "__main__":
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(build())
    print(f"wrote {OUT} ({OUT.stat().st_size // 1024} KB, {T:g} s loop)")
