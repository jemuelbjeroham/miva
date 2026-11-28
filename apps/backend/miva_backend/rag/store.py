"""Multimodal RAG over runbooks, past incidents, screenshots and Meet transcripts.

- Embeddings: Gemini multimodal embeddings (text + images).
- Store: Firestore collection `knowledge` with a vector field; use Firestore vector search (find_nearest).
- Every doc carries: kind (runbook|incident|screenshot|transcript), channel, fault_domain, approved(bool), version.
- Retrieval only returns approved docs to the planner; drafts are visible to the scribe only.
TODO(day4)
"""
