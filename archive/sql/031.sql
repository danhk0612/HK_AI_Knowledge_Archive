ALTER TABLE analysis_control ADD COLUMN question_input_limit integer CHECK (question_input_limit > 0);
CREATE TABLE question_step_usage (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, asked uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(), stage text NOT NULL,
    estimated integer NOT NULL, reported integer, status text NOT NULL
);
CREATE INDEX question_step_usage_recent ON question_step_usage (id DESC);
CREATE TABLE vision_result (
    object_key uuid PRIMARY KEY REFERENCES attachment(object_key) ON DELETE CASCADE,
    config text NOT NULL, description text NOT NULL, reuse_count integer NOT NULL DEFAULT 0
);
ALTER TABLE attachment ADD COLUMN refresh_text boolean NOT NULL DEFAULT false;
UPDATE attachment SET refresh_text=true WHERE search_text IS NOT NULL
    AND lower(filename) ~ '[.](pdf|docx|xlsx|pptx|txt|md|csv|tsv|json)$';
