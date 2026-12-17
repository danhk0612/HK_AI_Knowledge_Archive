ALTER TABLE analysis_control
    ADD COLUMN context_enabled boolean NOT NULL DEFAULT true,
    ADD COLUMN context_minutes integer NOT NULL DEFAULT 15 CHECK(context_minutes BETWEEN 1 AND 120),
    ADD COLUMN context_count integer NOT NULL DEFAULT 10 CHECK(context_count BETWEEN 1 AND 30),
    ADD COLUMN context_chars integer NOT NULL DEFAULT 2000 CHECK(context_chars BETWEEN 100 AND 8000),
    ADD COLUMN reply_depth integer NOT NULL DEFAULT 3 CHECK(reply_depth BETWEEN 0 AND 5),
    ADD COLUMN context_similar boolean NOT NULL DEFAULT false,
    ADD COLUMN context_same_thread boolean NOT NULL DEFAULT true;

CREATE TABLE analysis_context (
    chat bigint, id bigint, source_id bigint, version bigint NOT NULL,
    PRIMARY KEY(chat,id,source_id),
    FOREIGN KEY(chat,id) REFERENCES message ON UPDATE CASCADE ON DELETE CASCADE,
    FOREIGN KEY(chat,source_id) REFERENCES message ON UPDATE CASCADE ON DELETE CASCADE,
    CHECK(id<>source_id)
);
CREATE INDEX analysis_context_source ON analysis_context(chat,source_id);
