ALTER TABLE installation ADD COLUMN oidc_credentials bytea;
CREATE TABLE service_consent (
    chat bigint REFERENCES connection(chat), author bigint, terms_version integer NOT NULL,
    accepted_at timestamptz NOT NULL DEFAULT clock_timestamp(), PRIMARY KEY(chat,author)
);
