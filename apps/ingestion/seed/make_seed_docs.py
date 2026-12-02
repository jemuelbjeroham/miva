"""Builds the seed documents for the simulated estate (fictional; regenerate with this script, outputs are committed).

    uv run python apps/ingestion/seed/make_seed_docs.py
Writes into apps/ingestion/seed/documents/: a Word handbook (headings, tables, a diagram), a PDF vendor note (ruled
table, a chart), Markdown docs with images and pipe tables. Each format exercises the parser's text / table / image
split. Diagrams and charts are drawn here with Pillow.
"""

from __future__ import annotations

import io
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).resolve().parent / "documents"
IMG = OUT / "images"


def font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    return ImageFont.load_default(size=size)


def signal_chain() -> bytes:
    im = Image.new("RGB", (1200, 360), "white")
    d = ImageDraw.Draw(im)
    d.text((30, 20), "Signal chain - CH-04 path A (main)", fill="black", font=font(34))
    boxes = ["Source", "Playout", "Frame sync", "Audio proc.", "Encoder"]
    x = 30
    for i, b in enumerate(boxes):
        d.rounded_rectangle((x, 140, x + 180, 230), 12, outline="#1f4e79", width=4, fill="#dbe8f5")
        d.text((x + 20, 170), b, fill="black", font=font(26))
        if i < len(boxes) - 1:
            d.line((x + 180, 185, x + 230, 185), fill="black", width=4)
            d.polygon([(x + 230, 185), (x + 218, 177), (x + 218, 193)], fill="black")
        x += 230
    d.rounded_rectangle((x - 230 + 30, 270, x - 230 + 180, 330), 10, outline="#7a1f1f", width=3, fill="#f6dada")
    d.text((x - 230 + 50, 287), "Probe", fill="black", font=font(24))
    d.line((x - 230 + 105, 230, x - 230 + 105, 270), fill="#7a1f1f", width=3)
    d.text((30, 290), "Side B is identical and plays the same playlist in sync.", fill="#333333", font=font(22))
    return _png(im)


def lipsync_chart() -> bytes:
    w, h = 1000, 520
    im = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(im)
    d.text((40, 15), "CH-04 A lip-sync offset during a frame sync reference loss", fill="black", font=font(28))
    x0, y0, x1, y1 = 90, 470, 960, 80  # axes: 0..60 s, -20..+200 ms
    d.line((x0, y0, x1, y0), fill="black", width=2)
    d.line((x0, y0, x0, y1), fill="black", width=2)

    def px(t: float, ms: float) -> tuple[float, float]:
        return x0 + (x1 - x0) * t / 60, y0 - (y0 - y1) * (ms + 20) / 220

    for ms, colour, label in ((45, "#d98c00", "warning +45 ms"), (100, "#c00000", "critical +100 ms")):
        a, b = px(0, ms), px(60, ms)
        d.line((*a, *b), fill=colour, width=2)
        d.text((b[0] - 190, a[1] - 26), label, fill=colour, font=font(20))
    pts = [px(t, min(160, 160 * t / 40)) for t in range(0, 61)]
    d.line(pts, fill="#1f4e79", width=4)
    d.text((x0 + 300, y0 + 10), "time since reference loss (s)", fill="black", font=font(20))
    d.text((x0 - 80, y1 - 30), "audio late (ms)", fill="black", font=font(20))
    return _png(im)


def bitrate_chart() -> bytes:
    w, h = 1000, 460
    im = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(im)
    d.text((40, 15), "Encoder output bitrate - CH-01 A, starved encoder", fill="black", font=font(28))
    x0, y0, x1, y1 = 90, 410, 960, 80
    d.line((x0, y0, x1, y0), fill="black", width=2)
    d.line((x0, y0, x0, y1), fill="black", width=2)
    vals = [12] * 20 + [12 - i * 1.1 for i in range(10)] + [1.1] * 30
    pts = [(x0 + (x1 - x0) * i / 59, y0 - (y0 - y1) * v / 14) for i, v in enumerate(vals)]
    d.line(pts, fill="#1f4e79", width=4)
    d.text((x0 + 520, y0 - 70), "1.1 Mb/s: continuity errors,", fill="#c00000", font=font(20))
    d.text((x0 + 520, y0 - 45), "blocky picture", fill="#c00000", font=font(20))
    d.text((x0 + 10, y1 + 10), "12 Mb/s target", fill="black", font=font(20))
    return _png(im)


def wall_layout() -> bytes:
    im = Image.new("RGB", (1000, 620), "#111111")
    d = ImageDraw.Draw(im)
    tiles = ["CH-01 A", "CH-01 B", "CH-02 A", "CH-02 B", "CH-04 A", "CH-04 B", "CH-07 A", "CH-07 B",
             "CH-09 A", "CH-09 B", "CH-11 A", "CH-11 B", "LINK-1", "STU-1"]  # fmt: skip
    for i, t in enumerate(tiles):
        r, c = divmod(i, 4)
        x, y = 20 + c * 245, 20 + r * 150
        alarm = t == "CH-04 A"
        d.rectangle((x, y, x + 230, y + 135), outline="#ff3b3b" if alarm else "#3a7bd5", width=5 if alarm else 2,
                    fill="#1b2533")  # fmt: skip
        d.text((x + 10, y + 100), t, fill="white", font=font(22))
        if alarm:
            d.text((x + 10, y + 10), "LIP-SYNC +120 ms", fill="#ff3b3b", font=font(20))
    return _png(im)


def logo() -> bytes:
    im = Image.new("RGB", (240, 80), "#1f4e79")
    ImageDraw.Draw(im).text((20, 22), "MCR · SIM", fill="white", font=font(30))
    return _png(im)


def _png(im: Image.Image) -> bytes:
    buf = io.BytesIO()
    im.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def handbook(chain: bytes, logo_png: bytes) -> None:
    import docx
    from docx.shared import Inches

    d = docx.Document()
    d.core_properties.title = "MCR operations handbook"
    d.core_properties.subject = "How the master control room runs the simulated estate"
    d.add_picture(io.BytesIO(logo_png), width=Inches(1.2))
    d.add_heading("MCR operations handbook", 0)
    d.add_heading("Purpose", 1)
    d.add_paragraph(
        "This handbook explains how the master control room (MCR) watches and protects the six channels of the "
        "simulated estate. Operators watch the multiviewer wall; alarms come from the output probes. When an alarm "
        "is not handled automatically, the operator raises a ticket with MIVA and, for on-air issues, asks for a "
        "bridge so the right engineer can join."
    )
    d.add_heading("Roles", 1)
    t = d.add_table(rows=1, cols=3)
    t.style = "Table Grid"
    for c, txt in zip(t.rows[0].cells, ("Role", "Owns", "Joins the bridge when"), strict=True):
        c.text = txt
    for row in (
        ("Operator", "The wall, first look, tickets", "Always (raises it)"),
        (
            "Playout SRE",
            "Playout, frame sync, audio processor, encoder",
            "Black, freeze, lip-sync, mute, blocky picture",
        ),
        ("Video engineer", "Sources and contribution links", "No signal, feed loss, silent source"),
        ("Monitoring engineer", "Probes and the multiviewer", "An alarm the picture does not confirm"),
        ("Shift lead", "Priorities and approvals", "Any SEV1"),
    ):
        cells = t.add_row().cells
        for c, txt in zip(cells, row, strict=True):
            c.text = txt
    d.add_paragraph("Table 1: who owns what, and when they join a bridge.")
    d.add_heading("Signal chain", 1)
    d.add_paragraph(
        "Every channel has two identical paths. Path A is on air; path B is a hot standby playing the same playlist "
        "in sync. A fault upstream of the frame sync shows on both paths only when it is in a shared source such as "
        "the satellite link that feeds CH-09."
    )
    d.add_picture(io.BytesIO(chain), width=Inches(6))
    d.add_paragraph("Figure 1: the signal chain of CH-04 path A, with the output probe on the encoder.")
    d.add_heading("Escalation", 1)
    d.add_heading("During the day", 2)
    d.add_paragraph(
        "A critical alarm on an on-air path is a SEV1 or SEV2. The operator confirms on the wall, raises the ticket "
        "and asks MIVA for a bridge. If the backup path is clean, the shift lead may approve a changeover to side B "
        "while the engineer fixes side A. Lip-sync drift on CH-04 is a known issue: the frame sync can lose its "
        "reference; restarting the frame sync usually clears it."
    )
    d.add_heading("Out of hours", 2)
    d.add_paragraph(
        "Out of hours, the on-call playout SRE is paged through the rota. The duty desk can also be reached at "
        "ops-desk@example.test. Never restart an encoder on an on-air path without a changeover first unless the "
        "picture is already lost."
    )
    d.add_heading("Alarm thresholds", 1)
    t2 = d.add_table(rows=1, cols=3)
    t2.style = "Table Grid"
    for c, txt in zip(t2.rows[0].cells, ("Alarm", "Raised after", "Severity on air"), strict=True):
        c.text = txt
    for row in (("Black", "10 s", "critical"), ("Freeze", "15 s", "critical"), ("Silence", "4 s", "critical"),
                ("Lip-sync", "+45 ms for 3 s", "warning; critical above +100 ms"),
                ("Loudness", "-15 LUFS for 10 s", "warning"),
                ("Macroblocking", "continuity errors for 3 s", "warning")):  # fmt: skip
        cells = t2.add_row().cells
        for c, txt in zip(cells, row, strict=True):
            c.text = txt
    d.add_paragraph("Table 2: probe alarm thresholds on the multiviewer.")
    d.save(OUT / "mcr-operations-handbook.docx")


def vendor_pdf(bitrate_png: bytes) -> None:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import cm
    from reportlab.platypus import Image as RLImage
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    ss = getSampleStyleSheet()
    doc = SimpleDocTemplate(str(OUT / "encoder-field-notes.pdf"), pagesize=A4, title="Encoder field notes")
    flow = [
        Paragraph("Encoder field notes (simulated)", ss["Title"]),
        Paragraph(
            "These notes cover the contribution and distribution encoders in the simulated estate. The most common "
            "field issue is an encoder starved of CPU or bandwidth: the output bitrate collapses, the transport "
            "stream shows continuity errors (TR 101 290 priority 1) and viewers see a blocky, breaking-up picture.",
            ss["BodyText"],
        ),
        Spacer(1, 0.4 * cm),
        Paragraph("Error codes", ss["Heading2"]),
    ]
    rows = [["Code", "Meaning", "First action"],
            ["E-101", "Continuity errors on output TS", "Check bitrate; restart the encoder after changeover"],
            ["E-102", "Input lost", "Check the frame sync and source upstream"],
            ["E-205", "Audio delay compensation reset", "Re-apply the channel's lip-sync offset"],
            ["E-311", "Process exited (signal 11)", "Restart the encoder; collect the crash log"]]  # fmt: skip
    t = Table(rows, colWidths=[2.2 * cm, 6.5 * cm, 7.5 * cm])
    t.setStyle(
        TableStyle([("GRID", (0, 0), (-1, -1), 0.8, colors.black), ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey)])
    )
    flow += [t, Spacer(1, 0.5 * cm), Paragraph("What a starved encoder looks like", ss["Heading2"])]
    flow.append(RLImage(io.BytesIO(bitrate_png), width=15 * cm, height=6.9 * cm))
    flow.append(
        Paragraph(
            "After a configuration push added an extra rendition, the CH-01 A encoder dropped from 12 Mb/s to about "
            "1 Mb/s. Restarting it with the previous configuration restored the bitrate. Restart the encoder only "
            "after a changeover to side B when the channel is on air.",
            ss["BodyText"],
        )
    )
    doc.build(flow)


def markdown(wall_png_name: str, chart_png_name: str) -> None:
    (OUT / "channel-lineup.md").write_text(
        f"""---
id: DOC-CHANNEL-LINEUP
title: Channel line-up and multiviewer wall
doc_type: org
tags: [channels, multiviewer]
---
# Channel line-up and multiviewer wall

The simulated estate carries six channels. Each has a main path (A) and a backup path (B).

| Channel | Name | Input | Notes |
|---|---|---|---|
| CH-01 | Cinema One | playout server | films, long-form |
| CH-02 | Kids Planet | playout server | subtitles required |
| CH-04 | Drama Four | playout server | dialogue-heavy: watch lip-sync |
| CH-07 | Arts Seven | playout server | |
| CH-09 | Science Live | LINK-1 satellite link | live events; shares the link with the LINK-1 tile |
| CH-11 | Shorts Eleven | playout server | |

## The wall

The main wall shows both paths of every channel, the satellite feed and the studio.

![Main multiviewer wall with CH-04 A in alarm](images/{wall_png_name})

A tile with a red border has an alarm; the badge names it (for example LIP-SYNC +120 ms).
"""
    )
    (OUT / "rb-lipsync-drift.md").write_text(
        f"""---
id: RB-PLY-LIPSYNC
title: Lip-sync drift on a channel path
kind: runbook
doc_type: runbook
tags: [lipsync, frame_sync]
---
# Lip-sync drift on a channel path

Symptom: the probe's lip-sync alarm rises on one path (audio late), viewers see lips out of sync. Usually the frame
synchroniser on that path lost its reference and the audio alignment drifts over a minute or so.

![Lip-sync offset climbing after a reference loss](images/{chart_png_name})

1. Confirm on the wall that only one path drifts; the other path should read about 0 ms.
2. Check the frame sync logs on that path for "reference unstable".
3. If the path is on air and the other path is clean, ask the shift lead to approve a changeover.
4. Restart the frame sync on the drifting path (restart_pod, system frame_sync; needs approval).
5. Watch the offset return to 0 ms, then change back if you changed over.

| Offset | Severity | Action |
|---|---|---|
| under +45 ms | none | watch |
| +45 to +100 ms | warning | raise a ticket |
| over +100 ms | critical | bridge + restart frame sync |
"""
    )


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    IMG.mkdir(parents=True, exist_ok=True)
    chain, chart, bitrate, wall, lg = signal_chain(), lipsync_chart(), bitrate_chart(), wall_layout(), logo()
    (IMG / "wall-layout.png").write_bytes(wall)
    (IMG / "lipsync-drift.png").write_bytes(chart)
    handbook(chain, lg)
    vendor_pdf(bitrate)
    markdown("wall-layout.png", "lipsync-drift.png")
    for f in sorted(OUT.rglob("*")):
        if f.is_file():
            print(f"{f.relative_to(OUT)}  {f.stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()
