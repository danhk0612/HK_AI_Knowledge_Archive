CREATE TABLE installation (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    code_hash text,
    session_hash text,
    chat_mode text CHECK(chat_mode IN ('group','personal')),
    complete boolean NOT NULL DEFAULT false
);
INSERT INTO installation(complete)
SELECT EXISTS(SELECT 1 FROM connection) OR EXISTS(SELECT 1 FROM member);
