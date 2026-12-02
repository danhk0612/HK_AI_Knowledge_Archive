CREATE TABLE withdrawn_author (
    chat bigint REFERENCES connection(chat) ON DELETE CASCADE,
    author bigint NOT NULL,
    PRIMARY KEY (chat, author)
);
