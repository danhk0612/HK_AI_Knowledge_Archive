CREATE TABLE bot_source (
    chat bigint NOT NULL, author bigint NOT NULL, name text NOT NULL,
    since timestamptz NOT NULL DEFAULT date_trunc('second',clock_timestamp()),
    allow_ai boolean NOT NULL DEFAULT false, PRIMARY KEY(chat,author)
);
ALTER TABLE message ADD COLUMN bot_source boolean NOT NULL DEFAULT false;
CREATE VIEW receiver_source AS
SELECT m.chat,m.id,m.version,m.author,m.sent_at,m.kind,
       CASE m.kind WHEN 'location' THEN '위치 공유' WHEN 'contact' THEN '연락처 공유' ELSE m.body END AS body,
       m.deleted,CASE WHEN m.kind IN ('contact','location') THEN NULL ELSE m.metadata END AS metadata,m.file_status
FROM message m JOIN service_consent c USING(chat,author)
WHERE NOT m.bot_source AND NOT m.deleted AND c.terms_version=1 AND m.sent_at>=c.accepted_at
AND NOT EXISTS (SELECT 1 FROM withdrawn_author w WHERE w.chat=m.chat AND w.author=m.author)
UNION ALL
SELECT m.chat,m.id,m.version,m.author,m.sent_at,m.kind,
       CASE m.kind WHEN 'location' THEN '위치 공유' WHEN 'contact' THEN '연락처 공유' ELSE m.body END AS body,
       m.deleted,CASE WHEN m.kind IN ('contact','location') THEN NULL ELSE m.metadata END AS metadata,m.file_status
FROM message m JOIN bot_source b ON b.chat=m.origin_chat AND b.author=m.author
WHERE m.bot_source AND NOT m.desktop AND NOT m.deleted AND m.sent_at>=b.since;
CREATE OR REPLACE VIEW ai_source AS
SELECT s.* FROM receiver_source s JOIN message m USING(chat,id)
WHERE NOT m.bot_source OR EXISTS(SELECT 1 FROM bot_source b WHERE b.chat=m.origin_chat AND b.author=m.author AND b.allow_ai);
