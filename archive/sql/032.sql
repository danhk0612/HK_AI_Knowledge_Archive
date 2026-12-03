ALTER TABLE installation
    ADD COLUMN text_kib integer CHECK (text_kib > 0),
    ADD COLUMN file_mib integer CHECK (file_mib > 0),
    ADD COLUMN extensions text[] NOT NULL DEFAULT '{}';
