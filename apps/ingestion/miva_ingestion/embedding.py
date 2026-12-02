"""The embedder lives in `miva_graph.embedding`: ingestion (documents) and retrieval (queries) must embed the same
way (model, dimension, task prefixes), so both import it from the shared library."""

from miva_graph.embedding import (
    Embedder,
    GeminiEmbedder,
    HashEmbedder,
    document_text,
    genai_client,
    query_text,
    retry_after,
)

__all__ = ["Embedder", "GeminiEmbedder", "HashEmbedder", "document_text", "genai_client", "query_text", "retry_after"]
