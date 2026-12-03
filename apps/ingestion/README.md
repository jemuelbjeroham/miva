# MIVA knowledge ingestion (`apps/ingestion`, `miva_ingestion`)

A separate component that turns **past incidents** and **documents** into knowledge in Neo4j: one graph, plus four
vector collections. Run it as a service (port 8030) or from the CLI. The backend's learning loop calls it over HTTP
when a reviewed incident closes. Retrieval (the backend's `rag/`) reads the same graph through `libs/graph`, with the
same embedder (`miva_graph.embedding`), so queries and chunks are embedded the same way.

## The four collections
| Vector index (collection) | Chunk node | What is embedded | Chunker |
|---|---|---|---|
| `incident_chunks` | `IncidentChunk` | the ticket's `short_description` and `description` only | recursive (LangChain) |
| `document_chunks` | `DocChunk` | document text, per section | semantic |
| `image_descriptions` | `ImageDescription` | Gemini's reading of each image (kind, description, visible text) | one per image |
| `table_chunks` | `TableChunk` | each table as markdown, in row groups with the header repeated | table rows |

- **Embeddings:** Gemini `gemini-embedding-2` at 768 dimensions (`knowledge.embedding_dim`). Each text is sent as
  `title: … | text: …`, wrapped in its own `Content`.
- **Indexes:** cosine vector indexes, plus a full-text index over all chunk text for hybrid retrieval later.

## The graph
```
(:Incident {severity, root_cause, resolution, plan_summary, ticket, team, access_level, …})<-[:CHUNK_OF]-(:IncidentChunk)
(:Incident)<-[:NOTE_ON]-(:WorkNote {seq, at, author, text})        work notes: never embedded, read with the incident
   -[:AFFECTS]->(:Channel) -[:HAS_SYMPTOM]->(:Symptom) -[:INVOLVES]->(:System) -[:ORIGINATED_AT]->(:Component)
   -[:OWNED_BY]->(:Team) -[:TRACKED_IN]->(:Ticket) -[:CITES]->(:Document)
(:Document)<-[:CHUNK_OF]-(:DocChunk)-[:NEXT]->(:DocChunk)
(:Document)<-[:IN_DOCUMENT]-(:DocImage {data: raw bytes})<-[:DESCRIBES]-(:ImageDescription)
(:Document)<-[:IN_DOCUMENT]-(:DocTable {rows_json, markdown})<-[:PART_OF_TABLE]-(:TableChunk)
(:Document)-[:ABOUT_CHANNEL|ABOUT_SYMPTOM|ABOUT_SYSTEM {mentions}]->(…)
every chunk -[:MENTIONS]->(:Channel | :Symptom | :System | :Incident)      (:IngestionRun)-[:INGESTED]->(source)
```
- **Placeholders:** an incident or document named before it is ingested (a citation, an "INC-…" in a manual) is
  created as a placeholder and filled in later, so the relations hold whichever arrives first.
- **No model in the relations:** they come from `vocabulary.yaml` plus patterns (channel ids, incident ids, sides).

## Access levels
Every chunk, Document, DocImage and DocTable carries `access_level`: `general` < `operations` < `engineering` <
`restricted`. Retrieval filters on it inside the query (`policies/knowledge_access.yaml`: operators read general +
operations, SREs up to engineering, only MIVA's own troubleshooting workflow reads restricted).
- **Documents:** `--access-level` / the API's `access_level`, else the front matter `access_level`, else the default
  for the `doc_type` (`knowledge.default_access_levels`: runbooks and vendor manuals are engineering, handbooks
  operations, org docs general). An unknown level in config falls back to restricted, never wider.
- **Word / PDF:** no front matter, so a sidecar `<file>.meta.yaml` next to the file gives `id`, `title`,
  `doc_type`, `tags`, `access_level` (see `seed/documents/*.meta.yaml`). It is part of the content hash.
- **Incidents:** `IncidentRecord.access_level`, else `knowledge.incident_access_level` (operations).

## Metadata and eval labels
Every chunk carries `ChunkMetadata` (`libs/contracts/miva_contracts/knowledge.py`):
- **Source and position:** collection, source and parent ids, chunk index and count, chunker, field, section, page,
  doc type.
- **Filters:** channels, sides, symptoms, systems, fault domains, incident ids, severity, team, ticket, when it
  happened.
- **Provenance:** content hash, character and token counts, embedding model and dimensions, pipeline version.
- **Access:** `access_level` (also as the label `access:<level>`).
- **Eval fields:** `labels` (for example `symptom:lipsync`, `channel:CH-04`, `doc:RB-PLY-LIPSYNC`,
  `incident:INC-1001`) and `eval_split` (dev/test, a stable hash of the source).

Retrieval evals judge relevance by label, so recall@k and precision@k need no hand-marked chunk ids
(`evals/ranking.py`, `make eval COMPONENT=retrieval`).
`export-labels` writes the label table out.

## Pipelines
- **Past incidents:**
  1. Skip the record if its content hash is unchanged.
  2. Redact personal data (descriptions and work notes), then chunk the two descriptions recursively.
  3. Tag each chunk and add the record's own facts.
  4. Embed.
  5. Write one transaction that replaces the incident's previous version (chunks, work notes, relations).
- **Documents (`.md .txt .pdf .docx`):**
  1. Parse into text, images and tables. Parsing runs on the thread pool.
  2. Skip the file if its hash is unchanged.
  3. Text: semantic chunks per section.
  4. Images: Gemini describes each image, with the versioned prompt `prompts/image_description.md` and its
     context fenced as untrusted. Logos are stored but not embedded. If describing fails, the image's caption is
     used instead.
  5. Tables: row-group chunks.
  6. Tag, embed everything in one batched pass, then write one transaction that replaces the document.
- **Redaction:** emails, phone numbers and key-like strings are replaced before anything is embedded or stored.
  Counts are logged; the values never are.

## Run
```
make neo4j                         # Neo4j 2026.10 in Docker; NEO4J_PASSWORD in .env; UI http://localhost:7474
make ingest-incidents              # the seed past tickets (FILE=…; DRY=1 = no Neo4j, no Gemini; FORCE=1)
make ingest-docs                   # the seed documents + the backend's runbooks (DOCS=…; DRY=1; FORCE=1)
make knowledge-stats
make ingestion                     # the service on :8030
uv run python -m miva_ingestion export-labels --out labels.jsonl
```

Service endpoints (bearer `MEET_BOT_TOKEN` when set):
- `POST /ingest/incidents` takes `IncidentRecord[]` and returns an `IngestionRun`.
- `POST /ingest/documents` takes `{path, doc_type?, tags?, force?}`, with the path under `knowledge.docs_root`, and
  returns 202.
- `GET /runs`, `GET /runs/{id}` and `GET /stats`.

Seed data is in `seed/`: 18 fictional past tickets and documents built by `seed/make_seed_docs.py` (a Word
handbook, a PDF vendor note and Markdown with images and tables).

## Logs
JSON, via `miva_observability`. Each line carries `run_id` plus `incident_id` or `doc_id`, with counts, timings,
models and redaction counts, never the text. Main events:
- `incident ingestion started` / `finished`, `document parsed`, `document ingested`;
- `embedded`, `image described`;
- `incident written to graph`, `document written to graph`;
- `personal data redacted`, and the `… failed` lines.

## Tests and evals
- **Tests:** `uv run pytest apps/ingestion`. The Neo4j tests skip unless a Neo4j is reachable.
- **Evals:** `make eval COMPONENT=ingestion` runs offline (deterministic). `MODE=live` adds Gemini embeddings and
  image descriptions.
