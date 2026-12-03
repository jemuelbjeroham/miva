"""Documents pipeline: a file -> text, images and tables, each into its own collection, all tied to one Document.

file ─▶ parse (thread pool): text blocks · images (raw bytes) · tables (rows)        [parsing/]
     ─▶ unchanged? (file hash) ─▶ skip
     ─▶ text:   per section: redact ─▶ semantic chunks ─▶ document_chunks
     ─▶ images: dedupe ─▶ Gemini reads each into text (kind, description, visible text) ─▶ image_descriptions
                (logos are stored, not described; a failed description falls back to the caption)
     ─▶ tables: markdown in row groups, header repeated, with their caption ─▶ table_chunks
     ─▶ tag every chunk (channels, symptoms, systems, incidents) ─▶ embed all in one batched pass
     ─▶ access_level (request, else front matter, else the doc_type's default) on every chunk, image and table
     ─▶ ONE graph write replacing the previous version: Document ─ chunks ─ DocImage (raw) ─ DocTable (rows) ─
        MENTIONS / ABOUT_* relations to Channel, Symptom, System, Incident
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import get_args

from miva_config.config import KnowledgeSettings
from miva_contracts.knowledge import ACCESS_LEVELS, DocType, IngestionRun, IngestResult
from miva_observability import bind_context, get_logger

from ..chunking import semantic_chunks, table_chunks, table_markdown
from ..describer import AltTextDescriber, ImageDescriber, ImageReading
from ..embedding import Embedder, document_text
from ..metadata import build
from ..parsing import SUPPORTED, ImageBlock, ParsedDocument, TextBlock, parse_file
from ..redact import redact
from ..store import Chunk, DocumentWrite, ImageWrite, KnowledgeStore, TableWrite
from ..tagging import Mentions, tag
from .runs import finish_run, new_run

log = get_logger(__name__)
DOC_TYPES = set(get_args(DocType))


def expand(paths: list[Path], root: Path) -> list[tuple[Path, Path]]:
    """(file, its root): files as given, folders walked for supported files (sorted, so runs are repeatable).
    The root is the docs root when the path is inside it, else the folder given (the CLI can point anywhere; the
    API only inside the docs root). Ids and relative paths come from it; markdown images must be under it."""
    out: list[tuple[Path, Path]] = []
    for p in (x.resolve() for x in paths):
        base = root if p.is_relative_to(root) else (p if p.is_dir() else p.parent)
        if p.is_dir():
            out += [(f, base) for f in sorted(p.rglob("*")) if f.is_file() and f.suffix.lower() in SUPPORTED]
        elif p.is_file():
            out.append((p, base))
    return out


def _sections(blocks: list[TextBlock]) -> list[tuple[str | None, int | None, str]]:
    """Consecutive blocks of the same section (and page) joined, so a chunk never spans two sections."""
    out: list[tuple[str | None, int | None, str]] = []
    for b in blocks:
        if out and out[-1][0] == b.section and out[-1][1] == b.page:
            out[-1] = (b.section, b.page, f"{out[-1][2]}\n\n{b.text}")
        else:
            out.append((b.section, b.page, b.text))
    return out


class DocumentPipeline:
    def __init__(
        self,
        store: KnowledgeStore,
        embedder: Embedder,
        describer: ImageDescriber | None,
        cfg: KnowledgeSettings,
        *,
        root: Path | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.store, self.embedder, self.cfg, self.clock = store, embedder, cfg, clock
        self.describer = describer or AltTextDescriber()
        self.fallback = AltTextDescriber()
        self.root = (root or cfg.docs_root).resolve()

    async def ingest(
        self,
        paths: list[Path],
        *,
        doc_type: str | None = None,
        title: str | None = None,
        tags: list[str] | None = None,
        access_level: str | None = None,
        trigger: str = "cli",
        force: bool = False,
        dry_run: bool = False,
    ) -> IngestionRun:
        if access_level is not None and access_level not in ACCESS_LEVELS:
            raise ValueError(f"unknown access level {access_level!r} (one of {', '.join(ACCESS_LEVELS)})")
        files = expand(paths, self.root)
        run = new_run("documents", trigger, self.clock())
        with bind_context(run_id=run.run_id):
            log.info("document ingestion started", extra={"files": len(files), "trigger": trigger, "dry_run": dry_run})
            for f, base in files:
                res = await self._one(f, base, run.run_id, doc_type=doc_type, title=title if len(files) == 1 else None,
                                      tags=tags or [], access_level=access_level, force=force,
                                      dry_run=dry_run)  # fmt: skip
                run.results.append(res)
            finish_run(run, self.clock())
            if not dry_run:
                await self.store.record_run(run)
            log.info(
                "document ingestion finished",
                extra={"status": run.status, "ingested": run.ingested, "unchanged": run.unchanged, "failed": run.failed,
                       "chunks": run.chunks},
            )  # fmt: skip
        return run

    async def _one(
        self, path: Path, root: Path, run_id: str, *, doc_type: str | None, title: str | None, tags: list[str],
        access_level: str | None, force: bool,
        dry_run: bool,
    ) -> IngestResult:  # fmt: skip
        t0 = time.perf_counter()
        res = IngestResult(run_id=run_id, pipeline="documents", source_id=str(path.name), status="ingested")
        try:
            doc = await asyncio.to_thread(
                parse_file, path, root, min_px=self.cfg.image_min_px, max_bytes=self.cfg.image_max_bytes
            )
            res.source_id = doc.doc_id
            with bind_context(doc_id=doc.doc_id):
                res.warnings += doc.warnings
                log.info(
                    "document parsed",
                    extra={"path": doc.source_path, "text_blocks": len(doc.text), "images": len(doc.images),
                           "tables": len(doc.tables), "ms": _ms(t0)},
                )  # fmt: skip
                if not force and not dry_run and await self.store.source_hash("document", doc.doc_id) == doc.sha256:
                    res.status = "unchanged"
                    log.info("document unchanged: skipped")
                    return res
                doc.title = title or doc.title
                doc.tags = sorted({*doc.tags, *tags})
                kind = doc_type or doc.doc_type or "other"
                doc.doc_type = kind if kind in DOC_TYPES else "other"
                level = access_level or self._access_of(doc)
                status = str(doc.meta.get("status", "")).strip().lower()
                doc.meta["_approved"] = doc.meta.get("approved", True) is not False and status not in (
                    "draft",
                    "retired",
                )
                log.info("document access level", extra={"access_level": level, "doc_type": doc.doc_type})
                await self._build_and_write(doc, run_id, res, level, dry_run=dry_run)
        except Exception as e:  # noqa: BLE001 - one bad file must not stop the run
            res.status, res.error = "failed", f"{type(e).__name__}: {e}"[:300]
            log.exception("document ingestion failed", extra={"path": str(path)})
        res.ms = _ms(t0)
        return res

    def _access_of(self, doc: ParsedDocument) -> str:
        """Front matter `access_level` when it is a known level, else the default for the document's type."""
        fm = doc.meta.get("access_level")
        if isinstance(fm, str) and fm.strip().lower() in ACCESS_LEVELS:
            return fm.strip().lower()
        if fm is not None:
            doc.warnings.append(f"unknown access_level {str(fm)[:40]!r}: the doc_type default is used")
        level = self.cfg.default_access_levels.get(doc.doc_type or "other", "operations")
        return level if level in ACCESS_LEVELS else "restricted"  # a typo in config never widens access

    async def _build_and_write(
        self, doc: ParsedDocument, run_id: str, res: IngestResult, access_level: str, *, dry_run: bool
    ) -> None:
        cfg, now = self.cfg, self.clock()
        title, _ = redact(doc.title)
        redactions: dict[str, int] = {}

        def clean(text: str) -> str:
            out, counts = redact(text)
            for k, n in counts.items():
                redactions[k] = redactions.get(k, 0) + n
            return out

        # ---- text: semantic chunks per section
        texts: list[tuple[str, str | None, int | None]] = []  # chunk, section, page
        for section, page, body in _sections(doc.text):
            for c in await semantic_chunks(
                clean(body),
                self.embedder,
                percentile=cfg.semantic_breakpoint_percentile,
                buffer=cfg.semantic_buffer,
                min_chars=cfg.semantic_min_chars,
                max_chars=cfg.semantic_max_chars,
            ):
                texts.append((c, section, page))

        # ---- images: one description each (deduped by content)
        seen: dict[str, ImageReading | None] = {}
        readings = await asyncio.gather(*(self._describe(im, seen) for im in doc.images))

        # ---- tables: row groups
        table_texts: list[list[str]] = [
            [clean(x) for x in table_chunks(
                t.rows, context=" — ".join(x for x in (title, t.context) if x), rows_per_chunk=cfg.table_rows_per_chunk,
                max_cell=cfg.table_max_cell_chars)]
            for t in doc.tables
        ]  # fmt: skip

        # ---- one embedding pass for everything
        embed_in = [document_text(title, f"{s}\n{c}" if s else c) for c, s, _ in texts]
        desc_texts = [clean(r.as_text()) if r and r.kind != "logo" else None for r in readings]
        embed_in += [document_text(title, d) for d in desc_texts if d]
        embed_in += [document_text(title, x) for tt in table_texts for x in tt]
        vectors = iter(await self.embedder.embed(embed_in))

        def meta(text: str, cid: str, collection: str, parent: str, i: int, n: int, chunker: str, fld: str,
                 m: Mentions, section: str | None, page: int | None):  # fmt: skip
            return build(
                text=text, chunk_id=cid, collection=collection, source_type="document", source_id=doc.doc_id,
                parent_id=parent, index=i, count=n, chunker=chunker, field=fld, title=title, mentions=m,
                ingested_at=now, embedding_model=self.embedder.model, embedding_dim=self.embedder.dim,
                pipeline_version=cfg.pipeline_version, test_fraction=cfg.eval_test_fraction, section=section,
                page=page, doc_type=doc.doc_type, access_level=access_level,
                approved=bool(doc.meta.get("_approved", True)),
            )  # fmt: skip

        chunks = []
        for i, (c, section, page) in enumerate(texts):
            m = tag(f"{section or ''}\n{c}")
            md = meta(c, f"{doc.doc_id}:text:{i}", "document_chunks", doc.doc_id, i, len(texts), "semantic", "text",
                      m, section, page)  # fmt: skip
            chunks.append(Chunk(md, c, next(vectors)))

        images = []
        for im, reading, desc in zip(doc.images, readings, desc_texts, strict=True):
            iid = f"{doc.doc_id}:img:{im.index}"
            w = ImageWrite(
                id=iid, data=im.data, mime=im.mime, index=im.index, sha256=hashlib.sha256(im.data).hexdigest(),
                page=im.page, section=im.section, context=clean(im.context), width=im.width, height=im.height,
                kind=reading.kind if reading else None,
            )  # fmt: skip
            if desc:
                m = tag(f"{im.context}\n{desc}")
                md = meta(desc, f"{iid}:desc", "image_descriptions", iid, 0, 1, "image_description", "image", m,
                          im.section, im.page)  # fmt: skip
                w.description = Chunk(md, desc, next(vectors))
            images.append(w)

        tables = []
        for t, tt in zip(doc.tables, table_texts, strict=True):
            tid = f"{doc.doc_id}:tbl:{t.index}"
            tw = TableWrite(
                id=tid, index=t.index, page=t.page, section=t.section, context=clean(t.context),
                rows=[[clean(c) for c in r] for r in t.rows], markdown=clean(table_markdown(t.rows, 10_000)),
            )  # fmt: skip
            for j, x in enumerate(tt):
                md = meta(x, f"{tid}:rows:{j}", "table_chunks", tid, j, len(tt), "table_rows", "table", tag(x),
                          t.section, t.page)  # fmt: skip
                tw.chunks.append(Chunk(md, x, next(vectors)))
            tables.append(tw)

        all_chunks = chunks + [w.description for w in images if w.description] + [c for t in tables for c in t.chunks]
        mentions = Mentions()
        counts: dict[str, dict[str, int]] = {"channels": {}, "symptoms": {}, "systems": {}}
        for c in all_chunks:
            m = Mentions(set(c.meta.channels), set(c.meta.sides), set(c.meta.symptoms), set(c.meta.systems),
                         set(c.meta.fault_domains), set(c.meta.incident_ids))  # fmt: skip
            mentions = mentions | m
            for facet, vals in (("channels", m.channels), ("symptoms", m.symptoms), ("systems", m.systems)):
                for v in vals:
                    counts[facet][v] = counts[facet].get(v, 0) + 1
        if redactions:
            res.warnings.append(f"redacted {redactions}")
            log.info("personal data redacted", extra={"counts": redactions})
        res.chunks = {
            "document_chunks": len(chunks),
            "image_descriptions": sum(1 for w in images if w.description),
            "table_chunks": sum(len(t.chunks) for t in tables),
        }
        res.images, res.tables, res.mentions = len(images), len(tables), mentions.as_dict()
        if dry_run:
            res.status = "dry_run"
            return
        await self.store.write_document(
            DocumentWrite(
                id=doc.doc_id,
                title=title,
                doc_type=doc.doc_type or "other",
                source_path=doc.source_path,
                mime=doc.mime,
                sha256=doc.sha256,
                tags=doc.tags,
                run_id=run_id,
                ingested_at=now,
                chunks=chunks,
                images=images,
                tables=tables,
                mentions=mentions,
                mention_counts=counts,
                access_level=access_level,
            )  # fmt: skip
        )
        log.info("document ingested", extra={"chunks": res.chunks, "images": len(images), "tables": len(tables)})

    async def _describe(self, im: ImageBlock, seen: dict[str, ImageReading | None]) -> ImageReading | None:
        key = hashlib.sha256(im.data).hexdigest()
        if key in seen:
            return seen[key]
        reading: ImageReading | None
        if not self.cfg.describe_images:
            reading = await self.fallback.describe(im.data, im.mime, im.context)
        else:
            try:
                reading = await self.describer.describe(im.data, im.mime, im.context)
            except Exception as e:  # noqa: BLE001 - keep the image; fall back to its caption
                log.warning(
                    "image description failed: using its caption", extra={"index": im.index, "error": type(e).__name__}
                )
                reading = await self.fallback.describe(im.data, im.mime, im.context)
        seen[key] = reading
        return reading


def _ms(t0: float) -> int:
    return round((time.perf_counter() - t0) * 1000)
