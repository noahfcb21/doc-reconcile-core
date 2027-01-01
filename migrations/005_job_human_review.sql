-- Track latest human review disposition on jobs while keeping full history in audit_events
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS review_status TEXT;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS reviewed_by TEXT;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS reviewed_at TIMESTAMPTZ;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS review_notes TEXT;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'chk_jobs_review_status'
    ) THEN
        ALTER TABLE jobs
        ADD CONSTRAINT chk_jobs_review_status
        CHECK (
            review_status IS NULL
            OR review_status IN ('APPROVED', 'REJECTED', 'OVERRIDDEN')
        );
    END IF;
END
$$;

CREATE INDEX IF NOT EXISTS idx_audit_events_human_review_job
    ON audit_events ((payload->>'job_id'), created_at)
    WHERE stage = 'human_review';
