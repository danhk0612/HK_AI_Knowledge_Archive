CREATE TABLE attachment_consent (
    chat bigint REFERENCES connection(chat) ON DELETE CASCADE,
    author bigint NOT NULL,
    command_id bigint NOT NULL,
    PRIMARY KEY (chat, author)
);
