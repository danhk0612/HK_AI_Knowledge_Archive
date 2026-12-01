ALTER TABLE topic ADD COLUMN source_chat bigint;
ALTER TABLE topic ADD COLUMN source_id bigint;
ALTER TABLE topic ADD FOREIGN KEY(source_chat,source_id) REFERENCES message(chat,id);
