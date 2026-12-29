"""Composition root: the only place concrete classes are picked.

    async with IngestionApp(cfg) as app:            # Neo4j + Gemini (embeddings, image descriptions)
        await app.incidents.ingest(records)
        await app.documents.ingest([path])
    async with IngestionApp(cfg, dry_run=True)       # no network: memory store, hash embedder, captions as text
Tests pass their own store / embedder / describer.
"""

from __future__ import annotations

from miva_config import Settings, settings
from miva_graph.client import GraphClient
from miva_observability import get_logger

from .describer import AltTextDescriber, GeminiImageDescriber, ImageDescriber
from .embedding import Embedder, GeminiEmbedder, HashEmbedder
from .learning import Learner
from .neo4j_store import Neo4jKnowledgeStore
from .pipelines.documents import DocumentPipeline
from .pipelines.incidents import IncidentPipeline
from .store import KnowledgeStore, MemoryKnowledgeStore

log = get_logger(__name__)


class IngestionApp:
    def __init__(
        self,
        cfg: Settings | None = None,
        *,
        dry_run: bool = False,
        store: KnowledgeStore | None = None,
        embedder: Embedder | None = None,
        describer: ImageDescriber | None = None,
    ) -> None:
        self.cfg = cfg or settings()
        self.dry_run = dry_run
        self._store, self._embedder, self._describer = store, embedder, describer

    async def __aenter__(self) -> IngestionApp:
        k = self.cfg.knowledge
        if self._embedder is not None:
            self.embedder = self._embedder
        elif self.dry_run:
            self.embedder = HashEmbedder(k.embedding_dim)
        else:
            self.embedder = GeminiEmbedder(self.cfg)
        if self._describer is not None:
            self.describer = self._describer
        elif self.dry_run or not k.describe_images:
            self.describer = AltTextDescriber()
        else:
            self.describer = GeminiImageDescriber(self.cfg)
        if self._store is not None:
            self.store = self._store
        elif self.dry_run or k.store == "memory":
            self.store = MemoryKnowledgeStore(self.embedder.model, self.embedder.dim)
        else:
            graph = await GraphClient.from_settings(self.cfg).__aenter__()
            self.store = Neo4jKnowledgeStore(graph, embedding_model=self.embedder.model, dim=self.embedder.dim)
        await self.store.ensure_schema()
        self.incidents = IncidentPipeline(self.store, self.embedder, k)
        self.learner = Learner(self.store, self.incidents)
        self.documents = DocumentPipeline(self.store, self.embedder, self.describer, k)
        log.info(
            "ingestion ready",
            extra={
                "store": type(self.store).__name__,
                "embedder": self.embedder.model,
                "dim": self.embedder.dim,
                "describer": self.describer.model,
                "dry_run": self.dry_run,
            },
        )
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.store.aclose()
