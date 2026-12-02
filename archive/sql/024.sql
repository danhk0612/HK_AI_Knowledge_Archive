-- Existing web agreements now cover both kinds of collection. Preserve their original dates.
INSERT INTO collection_consent (chat,author,command_id)
SELECT c.chat,c.author,0 FROM service_consent c WHERE terms_version=1
AND NOT EXISTS (SELECT 1 FROM withdrawn_author w WHERE (w.chat,w.author)=(c.chat,c.author))
ON CONFLICT DO NOTHING;
INSERT INTO attachment_consent (chat,author,command_id)
SELECT c.chat,c.author,0 FROM service_consent c WHERE terms_version=1
AND NOT EXISTS (SELECT 1 FROM withdrawn_author w WHERE (w.chat,w.author)=(c.chat,c.author))
ON CONFLICT DO NOTHING;
