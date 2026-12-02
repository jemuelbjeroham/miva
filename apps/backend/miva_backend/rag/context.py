"""Context assembly: retrieval results as the troubleshooting model reads them (built by code, fenced by the caller).

Past incident:   [INC-1001] relevance 0.91 · SEV2 · CH-04 side A · team playout_sre · ticket T-1001
                   issue: … / description: … / work notes (oldest first): … / root cause: … / resolution: …
Document search: Search 1 "frame sync reference lost" -> 2 documents (best relevance 0.82), or why none came back,
                 then per document: the matched text, its images (what they show) and its tables (markdown).
All of it is UNTRUSTED data (tickets, notes and documents written by people): `fence_untrusted` before a model.
"""

from __future__ import annotations

from miva_contracts.retrieval import DocumentSearchResult, RetrievedDocument, RetrievedIncident


def incident_text(i: RetrievedIncident, *, description_chars: int = 900, note_chars: int = 300) -> str:
    where = " ".join(x for x in (i.channel, f"side {i.side}" if i.side else None) if x)
    head = " · ".join(
        x
        for x in (
            f"[{i.incident_id}] relevance {i.score:.2f}",
            i.severity,
            where or None,
            f"team {i.owning_team}" if i.owning_team else None,
            f"ticket {i.ticket_key}" if i.ticket_key else None,
        )
        if x
    )
    lines = [head, f"  issue: {i.short_description}"]
    if i.description and i.description != i.short_description:
        lines.append(f"  description: {i.description[:description_chars]}")
    if i.work_notes:
        lines.append("  work notes (oldest first):")
        for n in i.work_notes[:12]:
            when = f"{n.at:%Y-%m-%d %H:%M} " if n.at else ""
            lines.append(f"    - {when}{n.author or 'note'}: {n.text[:note_chars]}")
    if i.root_cause:
        lines.append(f"  root cause: {i.root_cause}")
    lines.append(f"  resolution: {i.resolution or '(no resolution recorded)'}")
    if i.citations:
        lines.append(f"  resolved with documents: {', '.join(i.citations)}")
    return "\n".join(lines)


def incidents_text(hits: list[RetrievedIncident]) -> str:
    return "\n\n".join(incident_text(i) for i in hits) or "(no similar past incident above the relevance floor)"


def document_text(d: RetrievedDocument, *, chunk_chars: int = 1200, max_chunks: int = 4) -> str:
    lines = [f'[{d.document_id}] "{d.title}" ({d.doc_type or "document"}) relevance {d.score:.2f}']
    for h in d.hits[:max_chunks]:
        if h.collection == "document_chunks":
            where = f" (section: {h.section})" if h.section else ""
            lines.append(f"  text{where}: {h.text[:chunk_chars]}")
    for im in d.images:
        where = ", ".join(x for x in (f"p.{im.page}" if im.page else None, im.section) if x)
        desc = im.description or "(not described)"
        lines.append(f"  image {im.image_id} ({im.kind or 'image'}{', ' + where if where else ''}): {desc[:900]}")
        if im.caption:
            lines.append(f"    caption: {im.caption[:300]}")
    for t in d.tables:
        where = f" (section: {t.section})" if t.section else ""
        cap = f" {t.caption[:200]}" if t.caption else ""
        lines.append(f"  table {t.table_id}{where}:{cap}\n{t.markdown}")
    return "\n".join(lines)


def search_text(n: int, r: DocumentSearchResult) -> str:
    if not r.hits:
        return f'Search {n} "{r.query}": no supporting document. {r.reason or ""}'.strip()
    head = f'Search {n} "{r.query}": {len(r.hits)} document(s), best relevance {r.stats.best_score:.2f}'
    return head + "\n" + "\n\n".join(document_text(d) for d in r.hits)
