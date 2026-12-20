CREATE TABLE IF NOT EXISTS verifications (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id UUID NOT NULL REFERENCES documents(id) ON DELETE RESTRICT,
    segment_id UUID NOT NULL REFERENCES document_segments(id) ON DELETE RESTRICT,
    extraction_id UUID REFERENCES extractions(id) ON DELETE RESTRICT,
    profile TEXT NOT NULL,
    overall_status TEXT NOT NULL,
    pass_count INTEGER NOT NULL DEFAULT 0 CHECK (pass_count >= 0),
    fail_count INTEGER NOT NULL DEFAULT 0 CHECK (fail_count >= 0),
    review_count INTEGER NOT NULL DEFAULT 0 CHECK (review_count >= 0),
    checks_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_verifications_doc_seg
    ON verifications(document_id, segment_id);
