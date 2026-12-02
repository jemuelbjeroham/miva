"""Markdown / plain text: front matter, headings -> sections, pipe tables -> TableBlocks, ![alt](file) -> ImageBlocks.

Images are read only from files next to the document (inside the docs root): never fetched from the network.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from .types import ImageBlock, ParsedDocument, TableBlock, TextBlock

_FRONT = re.compile(r"\A---\n(.*?)\n---\n", re.S)
_HEAD = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_IMG = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+\"([^\"]*)\")?\)")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")
MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}


def _row(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def parse_markdown(doc: ParsedDocument, raw: str, path: Path, root: Path) -> ParsedDocument:
    m = _FRONT.match(raw)
    if m:
        try:
            doc.meta = yaml.safe_load(m.group(1)) or {}
        except yaml.YAMLError:
            doc.warnings.append("front matter is not valid YAML: ignored")
        raw = raw[m.end() :]
    lines = raw.splitlines()
    heads: list[str] = []
    section: str | None = None
    para: list[str] = []
    last_text = ""

    def flush() -> None:
        nonlocal last_text
        text = "\n".join(para).strip()
        para.clear()
        if text:
            doc.text.append(TextBlock(text=text, section=section))
            last_text = text.splitlines()[-1][-200:]

    i = 0
    while i < len(lines):
        line = lines[i]
        h = _HEAD.match(line)
        if h:
            flush()
            level = len(h.group(1))
            heads = heads[: level - 1] + [h.group(2).strip()]
            section = " > ".join(heads)
            if not doc.title and level == 1:
                doc.title = h.group(2).strip()
            i += 1
            continue
        if "|" in line and i + 1 < len(lines) and _TABLE_SEP.match(lines[i + 1]):
            flush()
            rows = [_row(line)]
            i += 2
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                rows.append(_row(lines[i]))
                i += 1
            ctx = " — ".join(x for x in (section, last_text) if x)
            doc.tables.append(TableBlock(rows=rows, index=len(doc.tables), section=section, context=ctx))
            continue
        for im in _IMG.finditer(line):
            alt, src, title = im.group(1), im.group(2), im.group(3) or ""
            file = (path.parent / src).resolve()
            if src.startswith(("http://", "https://", "data:")) or not file.is_relative_to(root):
                doc.warnings.append(f"image {src!r} skipped: only local files inside the docs root are read")
                continue
            if not file.is_file():
                doc.warnings.append(f"image {src!r} not found")
                continue
            ctx = " — ".join(x for x in (section, alt, title, last_text) if x)
            doc.images.append(
                ImageBlock(
                    data=file.read_bytes(),
                    mime=MIME.get(file.suffix.lower(), "application/octet-stream"),
                    index=len(doc.images),
                    section=section,
                    context=ctx,
                )
            )
        stripped = _IMG.sub(lambda im: im.group(1), line)
        para.append(stripped)
        if not line.strip():
            flush()
        i += 1
    flush()
    return doc
