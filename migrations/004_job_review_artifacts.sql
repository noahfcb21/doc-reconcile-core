-- Persist per-job review payload, original filename, and sanitized XLSX path
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS original_filename TEXT;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS result_json JSONB;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS report_path TEXT;
