CREATE TABLE desktop_import_job (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    job_id uuid NOT NULL, chat bigint NOT NULL, actor bigint NOT NULL,
    generation integer NOT NULL, start_at timestamptz, end_at timestamptz,
    include_files boolean NOT NULL, selected integer NOT NULL, result jsonb, error text
);
