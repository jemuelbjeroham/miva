"""Parse a file into text, images and tables (the format-specific part of the documents pipeline).

    .md .markdown .txt -> markdown.py     .pdf -> pdf.py     .docx -> docx.py
The document id comes from the front matter `id` when there is one (runbooks: RB-MON-001), else from the path, so
re-ingesting the same file replaces it. Word and PDF files have no front matter: a sidecar `<file>.meta.yaml` next to
them gives the same keys (id, title, doc_type, tags, access_level) and wins over the file's own properties; it is part
of the content hash, so changing it (e.g. the access level) re-ingests the document. Images are normalised
(dimensions read, oversized ones downscaled to PNG).
"""

from __future__ import annotations

import hashlib
import io
import re
from pathlib import Path

import yaml
from PIL import Image

from .docx import parse_docx
from .markdown import parse_markdown
from .pdf import parse_pdf
from .types import ImageBlock, ParsedDocument, TableBlock, TextBlock

SUPPORTED = {".md": "text/markdown", ".markdown": "text/markdown", ".txt": "text/plain", ".pdf": "application/pdf",
             ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}  # fmt: skip

__all__ = ["SUPPORTED", "ImageBlock", "ParsedDocument", "TableBlock", "TextBlock", "doc_id_for", "parse_file"]


def doc_id_for(rel_path: str) -> str:
    stem = re.sub(r"[^a-z0-9]+", "-", rel_path.lower().rsplit(".", 1)[0]).strip("-")
    return f"DOC-{stem}"[:120]


def _normalise_images(doc: ParsedDocument, *, min_px: int, max_bytes: int) -> None:
    keep = []
    for im in doc.images:
        try:
            pic = Image.open(io.BytesIO(im.data))
            pic.load()
        except Exception:  # noqa: BLE001
            doc.warnings.append(f"image {im.index}: not a readable image, skipped")
            continue
        if pic.width < min_px or pic.height < min_px:
            continue  # icons, bullets, spacers
        if len(im.data) > max_bytes or im.mime not in ("image/png", "image/jpeg"):
            pic.thumbnail((1600, 1600))
            buf = io.BytesIO()
            pic.convert("RGB" if pic.mode not in ("RGB", "RGBA", "L") else pic.mode).save(buf, format="PNG")
            im.data, im.mime = buf.getvalue(), "image/png"
        im.width, im.height = pic.width, pic.height
        keep.append(im)
    for i, im in enumerate(keep):
        im.index = i
    doc.images = keep


def parse_file(path: Path, root: Path, *, min_px: int = 64, max_bytes: int = 4_000_000) -> ParsedDocument:
    ext = path.suffix.lower()
    if ext not in SUPPORTED:
        raise ValueError(f"unsupported file type {ext} (supported: {', '.join(sorted(SUPPORTED))})")
    data = path.read_bytes()
    rel = path.resolve().relative_to(root.resolve()).as_posix()
    sidecar_path = path.with_name(path.name + ".meta.yaml")
    sidecar_raw = sidecar_path.read_bytes() if sidecar_path.is_file() else b""
    doc = ParsedDocument(
        doc_id=doc_id_for(rel), title="", source_path=rel, mime=SUPPORTED[ext],
        sha256=hashlib.sha256(data + sidecar_raw).hexdigest(),
    )  # fmt: skip
    if ext == ".pdf":
        parse_pdf(doc, data, min_px=min_px)
    elif ext == ".docx":
        parse_docx(doc, data)
    else:
        parse_markdown(doc, data.decode("utf-8", errors="replace"), path, root.resolve())
    if sidecar_raw:
        try:
            side = yaml.safe_load(sidecar_raw.decode("utf-8", errors="replace")) or {}
        except yaml.YAMLError:
            side = None
        if isinstance(side, dict):
            doc.meta = {**(doc.meta or {}), **side}
        else:
            doc.warnings.append(f"{sidecar_path.name} is not a YAML mapping: ignored")
    meta = doc.meta or {}
    if isinstance(meta.get("id"), str) and meta["id"].strip():
        doc.doc_id = meta["id"].strip()[:120]
    if isinstance(meta.get("title"), str) and meta["title"].strip():
        doc.title = meta["title"].strip()[:200]
    doc.doc_type = meta.get("doc_type") or meta.get("kind")
    tags = meta.get("tags") or []
    doc.tags = [str(t)[:60] for t in tags][:20] if isinstance(tags, list) else []
    doc.title = doc.title or path.stem.replace("-", " ").replace("_", " ")
    _normalise_images(doc, min_px=min_px, max_bytes=max_bytes)
    return doc
