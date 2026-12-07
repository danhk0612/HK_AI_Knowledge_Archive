-- Older rows only record the UTC billing month.
ALTER TABLE ai_usage ADD COLUMN requested_at timestamptz;
ALTER TABLE ai_usage ALTER COLUMN requested_at SET DEFAULT clock_timestamp();
