"""PDF (pdfplumber): per page, ruled tables -> TableBlocks, the text outside them -> TextBlocks, embedded images ->
ImageBlocks (rendered from the page at 150 dpi, so any encoding comes out as PNG). Section = the page, plus the
largest-font line on it when it looks like a heading."""

from __future__ import annotations

import io

import pdfplumber

from .types import ImageBlock, ParsedDocument, TableBlock, TextBlock


def _inside(obj: dict, boxes: list[tuple[float, float, float, float]]) -> bool:
    cx, cy = (obj["x0"] + obj["x1"]) / 2, (obj["top"] + obj["bottom"]) / 2
    return any(x0 <= cx <= x1 and top <= cy <= bottom for x0, top, x1, bottom in boxes)


def _heading(page) -> str | None:
    words = page.extract_words(extra_attrs=["size"])
    if not words:
        return None
    biggest = max(w["size"] for w in words)
    body = sorted(w["size"] for w in words)[len(words) // 2]
    if biggest < body * 1.25:
        return None
    line = [w["text"] for w in words if abs(w["size"] - biggest) < 0.5]
    return " ".join(line)[:120] or None


def parse_pdf(doc: ParsedDocument, data: bytes, *, min_px: int) -> ParsedDocument:
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        info = pdf.metadata or {}
        if not doc.title and info.get("Title"):
            doc.title = str(info["Title"])[:200]
        for n, page in enumerate(pdf.pages, 1):
            heading = _heading(page)
            section = f"p.{n}" + (f" > {heading}" if heading else "")
            tables = page.find_tables()
            boxes = [t.bbox for t in tables]
            text = page.filter(lambda o, b=boxes: not _inside(o, b) if "x0" in o else True).extract_text() or ""
            if text.strip():
                doc.text.append(TextBlock(text=text.strip(), section=section, page=n))
            lead = (text.strip().splitlines() or [""])[-1][:200]
            for t in tables:
                rows = [[c or "" for c in r] for r in (t.extract() or []) if any(c for c in r)]
                if len(rows) >= 2:
                    doc.tables.append(
                        TableBlock(rows=rows, index=len(doc.tables), page=n, section=section, context=heading or lead)
                    )
            for im in page.images:
                x0, top, x1, bottom = im["x0"], im["top"], im["x1"], im["bottom"]
                if (x1 - x0) < min_px or (bottom - top) < min_px:
                    continue
                try:
                    pic = page.crop((max(x0, 0), max(top, 0), min(x1, page.width), min(bottom, page.height)))
                    rendered = pic.to_image(resolution=150).original
                    buf = io.BytesIO()
                    rendered.save(buf, format="PNG")
                except Exception as e:  # noqa: BLE001 - one broken image must not lose the document
                    doc.warnings.append(f"p.{n}: image not rendered ({type(e).__name__})")
                    continue
                doc.images.append(
                    ImageBlock(
                        data=buf.getvalue(),
                        mime="image/png",
                        index=len(doc.images),
                        page=n,
                        section=section,
                        context=heading or lead,
                        width=rendered.width,
                        height=rendered.height,
                    )
                )
    return doc
