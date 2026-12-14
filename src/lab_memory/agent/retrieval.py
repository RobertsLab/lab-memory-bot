"""Hybrid BM25 (Postgres FTS) + pgvector cosine retrieval with Reciprocal Rank Fusion."""

from __future__ import annotations

from datetime import date
from typing import Any

import psycopg

from lab_memory.ingest.embedder import embed_query


def compute_rrf_scores(
    fts_ids: list[int],
    vec_ids: list[int],
    *,
    k: int = 60,
    fts_weight: float = 1.0,
    vec_weight: float = 1.0,
) -> dict[int, float]:
    """Combine ranked ID lists via Reciprocal Rank Fusion."""
    scores: dict[int, float] = {}
    for rank, cid in enumerate(fts_ids, start=1):
        scores[cid] = scores.get(cid, 0.0) + fts_weight / (k + rank)
    for rank, cid in enumerate(vec_ids, start=1):
        scores[cid] = scores.get(cid, 0.0) + vec_weight / (k + rank)
    return scores


def _build_filter_clause(
    *,
    source_key: str | None = None,
    source_type: str | None = None,
    server: str | None = None,
    after_date: str | None = None,
) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []

    if source_key:
        clauses.append("d.source_key ILIKE %s")
        params.append(f"%{source_key}%")
    if source_type:
        clauses.append("d.source_type = %s")
        params.append(source_type)
    if server:
        clauses.append("(d.metadata->'servers' ? %s OR c.enriched_text ILIKE %s)")
        params.extend([server.lower(), f"%{server}%"])
    if after_date:
        clauses.append("d.doc_date >= %s::date")
        params.append(after_date)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    return where_sql, params


def hybrid_search(
    conn: psycopg.Connection,
    query: str,
    *,
    top_k: int = 8,
    candidate_pool: int = 30,
    source_key: str | None = None,
    source_type: str | None = None,
    server: str | None = None,
    after_date: str | None = None,
    embedding_model: str = "BAAI/bge-base-en-v1.5",
) -> list[dict[str, Any]]:
    """Run FTS + vector similarity search, fuse via RRF, and apply mild recency boost."""
    where_sql, filter_params = _build_filter_clause(
        source_key=source_key,
        source_type=source_type,
        server=server,
        after_date=after_date,
    )

    # 1. Full-text search (BM25-like ts_rank_cd)
    fts_where = (
        f"{where_sql} AND c.tsv @@ websearch_to_tsquery('english', %s)"
        if where_sql
        else "WHERE c.tsv @@ websearch_to_tsquery('english', %s)"
    )
    fts_rows = conn.execute(
        f"""
        SELECT c.id
        FROM chunks c
        JOIN documents d ON d.id = c.document_id
        {fts_where}
        ORDER BY ts_rank_cd(c.tsv, websearch_to_tsquery('english', %s)) DESC
        LIMIT %s
        """,
        (*filter_params, query, query, candidate_pool),
    ).fetchall()
    fts_ids = [r["id"] for r in fts_rows]

    # 2. Vector similarity search (pgvector cosine distance)
    q_vec = embed_query(query, model_name=embedding_model)
    vec_where = (
        f"{where_sql} AND c.embedding IS NOT NULL"
        if where_sql
        else "WHERE c.embedding IS NOT NULL"
    )
    vec_rows = conn.execute(
        f"""
        SELECT c.id
        FROM chunks c
        JOIN documents d ON d.id = c.document_id
        {vec_where}
        ORDER BY c.embedding <=> %s::vector
        LIMIT %s
        """,
        (*filter_params, q_vec, candidate_pool),
    ).fetchall()
    vec_ids = [r["id"] for r in vec_rows]

    fused = compute_rrf_scores(fts_ids, vec_ids)
    if not fused:
        return []

    candidate_ids = list(fused.keys())
    rows = conn.execute(
        """
        SELECT
            c.id AS chunk_id,
            c.document_id,
            c.heading_path,
            c.contextual_header,
            c.chunk_text,
            d.source_key,
            d.source_type,
            d.external_id,
            d.title,
            d.url,
            d.author,
            d.doc_date,
            d.metadata AS doc_metadata
        FROM chunks c
        JOIN documents d ON d.id = c.document_id
        WHERE c.id = ANY(%s)
        """,
        (candidate_ids,),
    ).fetchall()

    today = date.today()
    scored: list[dict[str, Any]] = []
    for r in rows:
        base = fused[r["chunk_id"]]
        # Mild recency boost (up to +15% for recent docs so current Klone/Quarto protocols rise)
        recency_mult = 1.0
        if r["doc_date"]:
            age_years = max(0.0, (today - r["doc_date"]).days / 365.25)
            recency_mult = 1.0 + 0.15 / (1.0 + age_years)

        scored.append(
            {
                "score": round(base * recency_mult, 6),
                "document_id": r["document_id"],
                "source_key": r["source_key"],
                "source_type": r["source_type"],
                "title": r["title"],
                "url": r["url"],
                "author": r["author"],
                "doc_date": r["doc_date"].isoformat() if r["doc_date"] else None,
                "heading_path": r["heading_path"],
                "contextual_header": r["contextual_header"],
                "chunk_text": r["chunk_text"],
                "metadata": r["doc_metadata"],
            }
        )

    scored.sort(key=lambda x: x["score"], reverse=True)
    return scored[:top_k]


def read_full_document(
    conn: psycopg.Connection,
    document_id: int,
    *,
    max_chars: int = 16000,
) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT id, source_key, source_type, external_id, title, url,
               author, doc_date, metadata, raw_content
        FROM documents
        WHERE id = %s
        """,
        (document_id,),
    ).fetchone()
    if not row:
        return None
    content = row["raw_content"]
    truncated = len(content) > max_chars
    return {
        "document_id": row["id"],
        "source_key": row["source_key"],
        "source_type": row["source_type"],
        "external_id": row["external_id"],
        "title": row["title"],
        "url": row["url"],
        "author": row["author"],
        "doc_date": row["doc_date"].isoformat() if row["doc_date"] else None,
        "metadata": row["metadata"],
        "content": content[:max_chars] + ("\n...[truncated]..." if truncated else ""),
    }


def list_recent_documents(
    conn: psycopg.Connection,
    *,
    source_key: str | None = None,
    source_type: str | None = None,
    limit: int = 15,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if source_key:
        clauses.append("source_key ILIKE %s")
        params.append(f"%{source_key}%")
    if source_type:
        clauses.append("source_type = %s")
        params.append(source_type)
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = conn.execute(
        f"""
        SELECT id AS document_id, source_key, source_type, title, url, author, doc_date
        FROM documents
        {where_sql}
        ORDER BY doc_date DESC NULLS LAST, updated_at DESC NULLS LAST
        LIMIT %s
        """,
        (*params, limit),
    ).fetchall()
    return [
        {
            **r,
            "doc_date": r["doc_date"].isoformat() if r["doc_date"] else None,
        }
        for r in rows
    ]
