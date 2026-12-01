CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE connection (singleton boolean PRIMARY KEY CHECK (singleton), chat bigint UNIQUE NOT NULL);
CREATE TABLE message (
    chat bigint REFERENCES connection(chat), id bigint NOT NULL, version bigint NOT NULL,
    author bigint, sent_at timestamptz, kind text, body text, deleted boolean NOT NULL,
    PRIMARY KEY(chat,id)
);
CREATE TABLE topic (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, name text NOT NULL, tags text[] NOT NULL DEFAULT '{}');
CREATE TABLE classification (
    chat bigint, id bigint, topic bigint REFERENCES topic ON DELETE SET NULL,
    manual boolean NOT NULL DEFAULT false, summary text, embedding vector, model text,
    PRIMARY KEY(chat,id), FOREIGN KEY(chat,id) REFERENCES message ON DELETE CASCADE
);
CREATE TABLE attachment (
    chat bigint, id bigint, object_key uuid PRIMARY KEY, filename text NOT NULL, digest text NOT NULL,
    FOREIGN KEY(chat,id) REFERENCES message ON DELETE CASCADE
);
CREATE TABLE discarded_file (object_key uuid PRIMARY KEY);
CREATE TABLE member (id bigint PRIMARY KEY, admin boolean NOT NULL);
CREATE TABLE room (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, owner bigint NOT NULL REFERENCES member,
    name text NOT NULL, shared boolean NOT NULL
);
CREATE TABLE invitation (room bigint REFERENCES room ON DELETE CASCADE, member bigint REFERENCES member, PRIMARY KEY(room,member));
CREATE TABLE chat_entry (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, room bigint NOT NULL REFERENCES room ON DELETE CASCADE, author bigint NOT NULL REFERENCES member, body text NOT NULL);
