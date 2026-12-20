CREATE TABLE IF NOT EXISTS documents (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    file_sha256 TEXT NOT NULL UNIQUE,
    original_filename TEXT NOT NULL,
    byte_size BIGINT NOT NULL CHECK (byte_size >= 0),
    page_count INTEGER,
    status TEXT NOT NULL DEFAULT 'INGESTED',
    ingested_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS document_segments (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id UUID NOT NULL REFERENCES documents(id) ON DELETE RESTRICT,
    segment_index INTEGER NOT NULL CHECK (segment_index >= 0),
    page_start INTEGER NOT NULL CHECK (page_start >= 1),
    page_end INTEGER NOT NULL CHECK (page_end >= page_start),
    segment_sha256 TEXT NOT NULL,
    detected_type TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (document_id, segment_index)
);

CREATE TABLE IF NOT EXISTS audit_events (
    id BIGSERIAL PRIMARY KEY,
    document_id UUID REFERENCES documents(id) ON DELETE RESTRICT,
    segment_id UUID REFERENCES document_segments(id) ON DELETE RESTRICT,
    event_type TEXT NOT NULL,
    stage TEXT NOT NULL,
    actor TEXT NOT NULL DEFAULT 'system',
    model_id TEXT,
    latency_ms INTEGER CHECK (latency_ms IS NULL OR latency_ms >= 0),
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_document_segments_doc_id
    ON document_segments(document_id);

CREATE INDEX IF NOT EXISTS idx_audit_events_doc_created
    ON audit_events(document_id, created_at);

CREATE OR REPLACE FUNCTION prevent_audit_mutation()
RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION 'audit_events is append-only; % operations are forbidden', TG_OP;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_audit_events_immutable ON audit_events;
CREATE TRIGGER trg_audit_events_immutable
BEFORE UPDATE OR DELETE ON audit_events
FOR EACH ROW EXECUTE FUNCTION prevent_audit_mutation();
