-- Soft-archive support for completed/failed jobs and faster queue sorting
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS archived_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_jobs_created_at_desc
    ON jobs (created_at DESC);

CREATE INDEX IF NOT EXISTS idx_jobs_active_created
    ON jobs (created_at DESC)
    WHERE archived_at IS NULL;
