ALTER TABLE installation ADD COLUMN bot_username text,
    ADD COLUMN telegram_credentials bytea,
    ADD COLUMN challenge text,
    ADD COLUMN challenge_until timestamptz,
    ADD COLUMN selected_chat bigint,
    ADD COLUMN installer_id bigint;
