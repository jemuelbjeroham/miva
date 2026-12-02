"""A document taken apart: text blocks (with their section and page), images (raw bytes) and tables (rows), each
with the text around it as context. Parsers fill this; the documents pipeline never sees the file format."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class TextBlock:
    text: str
    section: str | None = None  # heading path, "Escalation > Out of hours"
    page: int | None = None


@dataclass
class ImageBlock:
    data: bytes
    mime: str  # image/png, image/jpeg
    index: int  # order in the document
    page: int | None = None
    section: str | None = None
    context: str = ""  # alt text / caption / the heading and sentence before it
    width: int | None = None
    height: int | None = None


@dataclass
class TableBlock:
    rows: list[list[str]]  # first row = header
    index: int
    page: int | None = None
    section: str | None = None
    context: str = ""  # caption / heading before it


@dataclass
class ParsedDocument:
    doc_id: str
    title: str
    source_path: str  # relative to the docs root
    mime: str
    sha256: str
    doc_type: str | None = None
    tags: list[str] = field(default_factory=list)
    meta: dict = field(default_factory=dict)  # front matter / core properties (untrusted)
    text: list[TextBlock] = field(default_factory=list)
    images: list[ImageBlock] = field(default_factory=list)
    tables: list[TableBlock] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
