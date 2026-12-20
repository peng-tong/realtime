CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE SCHEMA IF NOT EXISTS kb;

CREATE TABLE IF NOT EXISTS kb.documents (
    id bigserial PRIMARY KEY,
    source_id text UNIQUE NOT NULL,
    title text NOT NULL,
    category text NOT NULL,
    department_code text,
    source text NOT NULL DEFAULT '模拟知识库',
    version integer NOT NULL DEFAULT 1,
    status text NOT NULL DEFAULT 'active'
        CHECK (status IN ('draft', 'active', 'archived')),
    effective_from date NOT NULL DEFAULT current_date,
    effective_to date,
    content text NOT NULL,
    metadata jsonb NOT NULL DEFAULT '{}',
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS kb.chunks (
    id bigserial PRIMARY KEY,
    document_id bigint NOT NULL REFERENCES kb.documents(id) ON DELETE CASCADE,
    chunk_no integer NOT NULL,
    content text NOT NULL,
    embedding vector(1024) NOT NULL,
    metadata jsonb NOT NULL DEFAULT '{}',
    tsv tsvector GENERATED ALWAYS AS (to_tsvector('simple', content)) STORED,
    UNIQUE (document_id, chunk_no)
);

CREATE TABLE IF NOT EXISTS kb.ingestion_jobs (
    id bigserial PRIMARY KEY,
    status text NOT NULL,
    detail jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_kb_chunks_embedding
    ON kb.chunks USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS idx_kb_chunks_content_trgm
    ON kb.chunks USING gin (content gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_kb_chunks_tsv
    ON kb.chunks USING gin (tsv);
CREATE INDEX IF NOT EXISTS idx_kb_documents_active
    ON kb.documents (status, category, department_code);

