CREATE TABLE site_brand (
    kind text PRIMARY KEY CHECK (kind IN ('logo','favicon')),
    png bytea NOT NULL,
    revision text NOT NULL
);
