CREATE SEQUENCE desktop_message_id START WITH 4611686018427387904;
ALTER TABLE message ADD COLUMN desktop boolean NOT NULL DEFAULT false;
ALTER TABLE message ADD COLUMN deleted_fingerprint bytea;
CREATE FUNCTION source_fingerprint(bigint,timestamptz,text,text) RETURNS bytea
LANGUAGE SQL STABLE AS $$
 SELECT sha256(convert_to(jsonb_build_array($1,extract(epoch from $2),$3,$4)::text,'UTF8'))
$$;
CREATE FUNCTION remember_deleted_source() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.deleted AND NOT OLD.deleted THEN
        NEW.deleted_fingerprint := source_fingerprint(OLD.author,OLD.sent_at,OLD.kind,OLD.body);
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER mark_deleted_source BEFORE UPDATE OF deleted ON message
FOR EACH ROW EXECUTE FUNCTION remember_deleted_source();
CREATE TABLE desktop_origin (
    chat bigint, fingerprint text, id bigint NOT NULL,
    PRIMARY KEY(chat,fingerprint), FOREIGN KEY(chat,id) REFERENCES message ON DELETE CASCADE
);
CREATE INDEX desktop_live_match ON message(chat,author,sent_at) WHERE NOT desktop AND NOT deleted;
CREATE INDEX desktop_deletion_match ON message(chat,deleted_fingerprint) WHERE deleted;
