CREATE TABLE discussion (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, day date NOT NULL,
    topic bigint NOT NULL REFERENCES topic ON DELETE CASCADE, summary text NOT NULL,
    UNIQUE(day,topic)
);
CREATE TABLE discussion_source (
    discussion bigint REFERENCES discussion ON DELETE CASCADE, chat bigint, id bigint,
    version bigint NOT NULL, PRIMARY KEY(discussion,chat,id),
    FOREIGN KEY(chat,id) REFERENCES message ON DELETE CASCADE
);
