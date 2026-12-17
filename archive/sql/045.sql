CREATE TABLE topic_source (
    topic bigint REFERENCES topic ON DELETE CASCADE,
    chat bigint,
    id bigint,
    version bigint NOT NULL,
    PRIMARY KEY (topic,chat,id),
    FOREIGN KEY (chat,id) REFERENCES message(chat,id) ON UPDATE CASCADE ON DELETE CASCADE
);
CREATE INDEX topic_source_message ON topic_source(chat,id);

CREATE TABLE topic_review (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    requested boolean NOT NULL DEFAULT false,
    last_run timestamptz,
    created integer NOT NULL DEFAULT 0,
    updated integer NOT NULL DEFAULT 0,
    assigned integer NOT NULL DEFAULT 0,
    failed boolean NOT NULL DEFAULT false,
    cycle bigint NOT NULL DEFAULT 0,
    finished boolean NOT NULL DEFAULT true
);
INSERT INTO topic_review DEFAULT VALUES;

ALTER TABLE classification ADD COLUMN topic_review_cycle bigint;
