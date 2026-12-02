CREATE OR REPLACE VIEW ai_source AS
SELECT m.chat,m.id,m.version,m.author,m.sent_at,m.kind,
       CASE m.kind WHEN 'location' THEN '위치 공유' WHEN 'contact' THEN '연락처 공유' ELSE m.body END AS body,
       m.deleted,CASE WHEN m.kind IN ('contact','location') THEN NULL ELSE m.metadata END AS metadata,m.file_status
FROM message m JOIN service_consent c USING(chat,author)
WHERE NOT m.deleted AND c.terms_version=1 AND m.sent_at>=c.accepted_at
AND NOT EXISTS (SELECT 1 FROM withdrawn_author w WHERE w.chat=m.chat AND w.author=m.author);
ALTER TABLE classification ADD COLUMN reindex_requested boolean NOT NULL DEFAULT false;
CREATE VIEW outdated_embedding AS
SELECT c.chat,c.id,c.reindex_requested FROM classification c JOIN ai_source s USING(chat,id)
JOIN ai_policy p ON p.role='embedding'
WHERE c.embedding IS NOT NULL AND c.model IS DISTINCT FROM
    (CASE WHEN p.gateway='openai' THEN 'openai-direct:' ELSE '' END || p.model);
