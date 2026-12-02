CREATE VIEW ai_source AS
SELECT m.* FROM message m JOIN service_consent c USING(chat,author)
WHERE NOT m.deleted AND c.terms_version=1 AND m.sent_at>=c.accepted_at
AND NOT EXISTS (SELECT 1 FROM withdrawn_author w WHERE w.chat=m.chat AND w.author=m.author);

ALTER TABLE chat_entry ADD COLUMN created_at timestamptz;
ALTER TABLE chat_entry ALTER COLUMN created_at SET DEFAULT clock_timestamp();
