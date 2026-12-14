"""End-to-end incremental ingestion pipeline for Roberts Lab sources."""

from __future__ import annotations

from rich.console import Console

from lab_memory.config import Settings, get_settings
from lab_memory.db import (
    get_conn,
    get_existing_doc_hash,
    get_sync_state,
    update_sync_state,
    upsert_document_with_chunks,
)
from lab_memory.ingest.chunker import TextChunk, chunk_markdown
from lab_memory.ingest.contextualizer import ClaudeContextualizer
from lab_memory.ingest.embedder import embed_texts
from lab_memory.ingest.github_sync import (
    IngestedDocument,
    collect_repo_documents,
    fetch_github_issues,
    load_sources_config,
    sync_git_repo,
)

console = Console()


def run_ingestion(
    *,
    settings: Settings | None = None,
    repo_filter: str | None = None,
    use_batch: bool = False,
    skip_enrich: bool = False,
    limit_per_source: int | None = None,
) -> dict[str, int]:
    """Sync configured repos/issues, contextualize changed docs, embed, and store in Postgres."""
    cfg = settings or get_settings()
    sources = load_sources_config(cfg.sources_file)
    if repo_filter:
        sources = [s for s in sources if s.repo.lower() == repo_filter.lower()]
        if not sources:
            raise ValueError(f"Repo '{repo_filter}' not found in {cfg.sources_file}")

    contextualizer = (
        None
        if skip_enrich or not cfg.anthropic_api_key
        else ClaudeContextualizer(api_key=cfg.anthropic_api_key, model=cfg.claude_enrich_model)
    )

    stats = {"scanned": 0, "skipped_unchanged": 0, "indexed": 0, "chunks": 0}
    pending: list[tuple[IngestedDocument, list[TextChunk]]] = []

    with get_conn(cfg) as conn:
        for src in sources:
            console.print(f"[bold cyan]Syncing repo:[/] {src.repo} ({src.branch})")
            local_dir, head_sha = sync_git_repo(src.repo, src.branch, cfg.repo_cache_dir)
            docs = collect_repo_documents(src, local_dir, limit=limit_per_source)

            if src.ingest_issues:
                sync_info = get_sync_state(conn, f"{src.repo}#issues")
                since_iso = (
                    sync_info["last_synced_at"].isoformat()
                    if sync_info and sync_info.get("last_synced_at")
                    else None
                )
                console.print(f"[cyan]Fetching GitHub issues for {src.repo}...[/]")
                issue_docs = fetch_github_issues(
                    src.repo,
                    github_token=cfg.github_token,
                    since_iso=since_iso,
                    max_issues=limit_per_source or 500,
                )
                docs.extend(issue_docs)
                update_sync_state(conn, f"{src.repo}#issues", extra={"count": len(issue_docs)})

            update_sync_state(conn, src.repo, last_commit_sha=head_sha)

            for doc in docs:
                stats["scanned"] += 1
                existing_hash = get_existing_doc_hash(conn, doc.source_key, doc.external_id)
                if existing_hash == doc.content_hash:
                    stats["skipped_unchanged"] += 1
                    continue

                chunks = chunk_markdown(
                    doc.raw_content,
                    target_chars=cfg.chunk_target_chars,
                    overlap_chars=cfg.chunk_overlap_chars,
                    max_chunks=cfg.max_chunks_per_doc,
                )
                if chunks:
                    pending.append((doc, chunks))

    if not pending:
        console.print("[green]All documents are up to date.[/]")
        return stats

    console.print(f"[bold]Enriching & indexing {len(pending)} new/changed documents...[/]")

    enriched_map: dict[str, tuple[dict, list[str]]] = {}
    if contextualizer and use_batch:
        console.print("[yellow]Submitting enrichment job to Anthropic Batch API...[/]")
        enriched_map = contextualizer.enrich_many_batch(pending)
    elif contextualizer:
        for i, (doc, chunks) in enumerate(pending, 1):
            console.print(f"  [{i}/{len(pending)}] Contextualizing {doc.source_key}/{doc.external_id}")
            uid = f"{doc.source_key}::{doc.external_id}"
            enriched_map[uid] = contextualizer.enrich_document_sync(doc, chunks)

    with get_conn(cfg) as conn:
        for doc, chunks in pending:
            uid = f"{doc.source_key}::{doc.external_id}"
            extracted_meta, headers = enriched_map.get(uid, ({}, [""] * len(chunks)))
            merged_meta = {**doc.metadata, **extracted_meta}

            texts_to_embed = [
                f"{hdr}\n\n{ch.chunk_text}" if hdr else ch.chunk_text
                for ch, hdr in zip(chunks, headers)
            ]
            embeddings = embed_texts(texts_to_embed, model_name=cfg.embedding_model)

            chunk_rows = [
                {
                    "chunk_index": ch.chunk_index,
                    "heading_path": ch.heading_path,
                    "chunk_text": ch.chunk_text,
                    "contextual_header": hdr,
                    "embedding": emb,
                    "metadata": {
                        "source_key": doc.source_key,
                        "source_type": doc.source_type,
                        "doc_date": doc.doc_date.isoformat() if doc.doc_date else None,
                        "servers": merged_meta.get("servers", []),
                        "species": merged_meta.get("species", []),
                        "tools": merged_meta.get("tools", []),
                    },
                }
                for ch, hdr, emb in zip(chunks, headers, embeddings)
            ]

            upsert_document_with_chunks(
                conn,
                source_key=doc.source_key,
                source_type=doc.source_type,
                external_id=doc.external_id,
                title=doc.title,
                url=doc.url,
                author=doc.author,
                doc_date=doc.doc_date,
                updated_at=doc.updated_at,
                content_hash=doc.content_hash,
                raw_content=doc.raw_content,
                doc_metadata=merged_meta,
                chunks=chunk_rows,
            )
            stats["indexed"] += 1
            stats["chunks"] += len(chunk_rows)

    console.print(f"[bold green]Done![/] {stats}")
    return stats
