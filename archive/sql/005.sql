CREATE TABLE backup_request(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    requested_at timestamptz NOT NULL DEFAULT now(), completed_at timestamptz);
