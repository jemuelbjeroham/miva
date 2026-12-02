"""Word (.docx, python-docx): the body in order. Heading styles -> sections, tables -> TableBlocks, pictures in runs
-> ImageBlocks (the raw image part), everything else -> TextBlocks. Captions ("Figure …", "Table …") become context."""

from __future__ import annotations

import io

import docx
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph

from .types import ImageBlock, ParsedDocument, TableBlock, TextBlock


def _blocks(document):
    for child in document.element.body.iterchildren():
        if child.tag == qn("w:p"):
            yield Paragraph(child, document)
        elif child.tag == qn("w:tbl"):
            yield Table(child, document)


def parse_docx(doc: ParsedDocument, data: bytes) -> ParsedDocument:
    d = docx.Document(io.BytesIO(data))
    props = d.core_properties
    if not doc.title and props.title:
        doc.title = props.title[:200]
    doc.meta = {k: v for k, v in {"subject": props.subject, "keywords": props.keywords}.items() if v}
    heads: dict[int, str] = {}  # level -> heading text (Title = 0)
    section: str | None = None
    para: list[str] = []
    last = ""

    def flush() -> None:
        text = "\n".join(para).strip()
        para.clear()
        if text:
            doc.text.append(TextBlock(text=text, section=section))

    for b in _blocks(d):
        if isinstance(b, Table):
            flush()
            rows = [[c.text.strip() for c in r.cells] for r in b.rows]
            rows = [r for r in rows if any(r)]
            if len(rows) >= 2:
                doc.tables.append(
                    TableBlock(
                        rows=rows,
                        index=len(doc.tables),
                        section=section,
                        context=" — ".join(x for x in (section, last) if x),
                    )
                )
            continue
        style = (b.style.name or "").lower() if b.style is not None else ""
        text = b.text.strip()
        if style.startswith("heading") or style == "title":
            flush()
            level = 0 if style == "title" else int("".join(ch for ch in style if ch.isdigit()) or 1)
            heads = {k: v for k, v in heads.items() if k < level} | {level: text}
            section = " > ".join(heads[k] for k in sorted(heads) if heads[k])
            if not doc.title and level <= 1:
                doc.title = text
            continue
        for blip in b._p.iter(qn("a:blip")):
            rid = blip.get(qn("r:embed"))
            part = d.part.related_parts.get(rid) if rid else None
            if part is None or not getattr(part, "content_type", "").startswith("image/"):
                continue
            doc.images.append(
                ImageBlock(
                    data=part.blob,
                    mime=part.content_type,
                    index=len(doc.images),
                    section=section,
                    context=" — ".join(x for x in (section, last) if x),
                )
            )
        if text:
            if text.lower().startswith(("figure", "fig.")) and doc.images:
                doc.images[-1].context = f"{text} — {doc.images[-1].context}".strip(" —")
            elif text.lower().startswith("table") and doc.tables:
                doc.tables[-1].context = f"{text} — {doc.tables[-1].context}".strip(" —")
            para.append(text)
            last = text[-200:]
        else:
            flush()
    flush()
    return doc
