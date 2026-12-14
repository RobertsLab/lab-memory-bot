-- Roberts Lab Memory Bot — Postgres + pgvector schema
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- Tracks incremental sync cursors per source
CREATE TABLE IF NOT EXISTS sync_state (
    source_key TEXT PRIMARY KEY,
    last_commit_sha TEXT,
    last_synced_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    extra JSONB NOT NULL DEFAULT '{}'::jsonb
);

-- Full source documents (notebook posts, handbook pages, GitHub issues/discussions, scripts)
CREATE TABLE IF NOT EXISTS documents (
    id BIGSERIAL PRIMARY KEY,
    source_key TEXT NOT NULL,           -- e.g. "RobertsLab/sams-notebook"
    source_type TEXT NOT NULL,          -- "handbook" | "notebook" | "issue" | "discussion" | "repo_doc"
    external_id TEXT NOT NULL,          -- file path or "issue#1234"
    title TEXT NOT NULL,
    url TEXT NOT NULL,                  -- canonical clickable GitHub / web URL
    author TEXT,
    doc_date DATE,                      -- publication / post / issue creation date
    updated_at TIMESTAMPTZ,
    content_hash TEXT NOT NULL,         -- sha256 to skip unchanged docs
    raw_content TEXT NOT NULL,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (source_key, external_id)
);

CREATE INDEX IF NOT EXISTS idx_documents_source_key ON documents (source_key);
CREATE INDEX IF NOT EXISTS idx_documents_doc_date ON documents (doc_date DESC NULLS LAST);
CREATE INDEX IF NOT EXISTS idx_documents_metadata ON documents USING GIN (metadata);

-- Contextualized chunks for hybrid BM25 + vector retrieval
CREATE TABLE IF NOT EXISTS chunks (
    id BIGSERIAL PRIMARY KEY,
    document_id BIGINT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    chunk_index INT NOT NULL,
    heading_path TEXT,                  -- e.g. "Methods > Bismark Alignment"
    chunk_text TEXT NOT NULL,
    contextual_header TEXT NOT NULL DEFAULT '',
    enriched_text TEXT GENERATED ALWAYS AS (
        CASE
            WHEN contextual_header <> '' THEN contextual_header || E'\n\n' || chunk_text
            ELSE chunk_text
        END
    ) STORED,
    tsv TSVECTOR GENERATED ALWAYS AS (
        to_tsvector('english', coalesce(heading_path, '') || ' ' || contextual_header || ' ' || chunk_text)
    ) STORED,
    -- BAAI/bge-base-en-v1.5 produces 768-dim embeddings
    embedding VECTOR(768),
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    UNIQUE (document_id, chunk_index)
);

CREATE INDEX IF NOT EXISTS idx_chunks_document_id ON chunks (document_id);
CREATE INDEX IF NOT EXISTS idx_chunks_tsv ON chunks USING GIN (tsv);
CREATE INDEX IF NOT EXISTS idx_chunks_metadata ON chunks USING GIN (metadata);
CREATE INDEX IF NOT EXISTS idx_chunks_embedding ON chunks
    USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);

-- Query & feedback log for building the lab eval suite
CREATE TABLE IF NOT EXISTS query_logs (
    id BIGSERIAL PRIMARY KEY,
    interface TEXT NOT NULL,            -- "cli" | "api" | "mcp" | "github_triage" | "slack"
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    cited_urls JSONB NOT NULL DEFAULT '[]'::jsonb,
    model TEXT NOT NULL,
    latency_ms INT,
    feedback INT,                       -- +1 / -1
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
