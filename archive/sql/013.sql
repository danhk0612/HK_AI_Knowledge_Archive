ALTER TABLE ai_usage
    ADD COLUMN gateway text,
    ADD COLUMN model text,
    ADD COLUMN total_tokens bigint CHECK (total_tokens >= 0);
