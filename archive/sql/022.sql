ALTER TABLE installation ADD COLUMN generation bigint NOT NULL DEFAULT 0,
    ADD COLUMN receiver_revision bigint NOT NULL DEFAULT 0,
    ADD COLUMN session_revision bigint NOT NULL DEFAULT 0,
    ADD COLUMN pending_oidc bytea;
