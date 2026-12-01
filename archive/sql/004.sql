ALTER TABLE chat_entry ADD COLUMN generated boolean NOT NULL DEFAULT false;
CREATE TABLE citation(entry bigint REFERENCES chat_entry ON DELETE CASCADE,
    chat bigint, id bigint, version bigint NOT NULL, PRIMARY KEY(entry,chat,id),
    FOREIGN KEY(chat,id) REFERENCES message ON DELETE CASCADE);
