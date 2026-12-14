"""Postgres + pgvector connection helpers and document/chunk persistence."""

from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import date, datetime
from typing import Any, Iterator

import psycopg
from pgvector.psycopg import register_vector
from psycopg.rows import dict_row

from lab_memory.config import Settings, get_settings


@contextmanager
def get_conn(settings: Settings | None = None) -> Iterator[psycopg.Connection]:
    cfg = settings or get_settings()
    conn = psycopg.connect(cfg.database_url, row_factory=dict_row)
    try:
        register_vector(conn)
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def get_existing_doc_hash(
    conn: psycopg.Connection, source_key: str, external_id: str
) -> str | None:
    row = conn.execute(
        "SELECT content_hash FROM documents WHERE source_key = %s AND external_id = %s",
        (source_key, external_id),
    ).fetchone()
    return row["content_hash"] if row else None


def upsert_document_with_chunks(
    conn: psycopg.Connection,
    *,
    source_key: str,
    source_type: str,
    external_id: str,
    title: str,
    url: str,
    author: str | None,
    doc_date: date | None,
    updated_at: datetime | None,
    content_hash: str,
    raw_content: str,
    doc_metadata: dict[str, Any],
    chunks: list[dict[str, Any]],
) -> int:
    """Upsert a document and atomically replace its chunks."""
    row = conn.execute(
        """
        INSERT INTO documents (
            source_key, source_type, external_id, title, url,
            author, doc_date, updated_at, content_hash, raw_content, metadata
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
        ON CONFLICT (source_key, external_id) DO UPDATE SET
            source_type = EXCLUDED.source_type,
            title = EXCLUDED.title,
            url = EXCLUDED.url,
            author = EXCLUDED.author,
            doc_date = EXCLUDED.doc_date,
            updated_at = EXCLUDED.updated_at,
            content_hash = EXCLUDED.content_hash,
            raw_content = EXCLUDED.raw_content,
            metadata = EXCLUDED.metadata
        RETURNING id
        """,
        (
            source_key,
            source_type,
            external_id,
            title,
            url,
            author,
            doc_date,
            updated_at,
            content_hash,
            raw_content,
            json.dumps(doc_metadata),
        ),
    ).fetchone()
    doc_id: int = row["id"]

    conn.execute("DELETE FROM chunks WHERE document_id = %s", (doc_id,))

    for ch in chunks:
        conn.execute(
            """
            INSERT INTO chunks (
                document_id, chunk_index, heading_path,
                chunk_text, contextual_header, embedding, metadata
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb)
            """,
            (
                doc_id,
                ch["chunk_index"],
                ch.get("heading_path", ""),
                ch["chunk_text"],
                ch.get("contextual_header", ""),
                ch["embedding"],
                json.dumps(ch.get("metadata", {})),
            ),
        )
    return doc_id


def update_sync_state(
    conn: psycopg.Connection,
    source_key: str,
    last_commit_sha: str | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO sync_state (source_key, last_commit_sha, last_synced_at, extra)
        VALUES (%s, %s, NOW(), %s::jsonb)
        ON CONFLICT (source_key) DO UPDATE SET
            last_commit_sha = COALESCE(EXCLUDED.last_commit_sha, sync_state.last_commit_sha),
            last_synced_at = NOW(),
            extra = sync_state.extra || EXCLUDED.extra
        """,
        (source_key, last_commit_sha, json.dumps(extra or {})),
    )


def get_sync_state(conn: psycopg.Connection, source_key: str) -> dict[str, Any] | None:
    return conn.execute(
        "SELECT * FROM sync_state WHERE source_key = %s", (source_key,)
    ).fetchone()


def get_db_stats(conn: psycopg.Connection) -> dict[str, Any]:
    docs = conn.execute(
        """
        SELECT source_key, source_type, COUNT(*) AS doc_count,
               MIN(doc_date) AS earliest_date, MAX(doc_date) AS latest_date
        FROM documents
        GROUP BY source_key, source_type
        ORDER BY source_key, source_type
        """
    ).fetchall()
    total_chunks = conn.execute("SELECT COUNT(*) AS n FROM chunks").fetchone()["n"]
    total_queries = conn.execute("SELECT COUNT(*) AS n FROM query_logs").fetchone()["n"]
    return {
        "sources": docs,
        "total_chunks": total_chunks,
        "total_queries": total_queries,
    }


def log_query(
    conn: psycopg.Connection,
    *,
    interface: str,
    question: str,
    answer: str,
    cited_urls: list[str],
    model: str,
    latency_ms: int,
) -> None:
    conn.execute(
        """
        INSERT INTO query_logs (interface, question, answer, cited_urls, model, latency_ms)
        VALUES (%s, %s, %s, %s::jsonb, %s, %s)
        """,
        (interface, question, answer, json.dumps(cited_urls), model, latency_ms),
    )
