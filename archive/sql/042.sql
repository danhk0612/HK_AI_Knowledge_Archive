ALTER TABLE analysis_control ADD COLUMN skip_text_chars integer NOT NULL DEFAULT 0 CHECK(skip_text_chars>=0);

CREATE VIEW short_analysis_text AS
SELECT m.chat,m.id FROM message m CROSS JOIN analysis_control settings
WHERE NOT m.deleted AND coalesce(m.kind,'text')='text' AND m.file_status IS NULL
  AND settings.skip_text_chars>0 AND char_length(btrim(m.body,E' \t\r\n'))<=settings.skip_text_chars
  AND NOT EXISTS (SELECT 1 FROM attachment a WHERE (a.chat,a.id)=(m.chat,m.id));

CREATE OR REPLACE VIEW pending_analysis AS
SELECT s.*,m.analysis_queue FROM ai_source s JOIN message m USING(chat,id)
LEFT JOIN daily_result d USING(chat,id)
WHERE (s.body<>'' OR s.file_status='ready') AND d.version IS DISTINCT FROM s.version
  AND NOT EXISTS (SELECT 1 FROM short_analysis_text x WHERE (x.chat,x.id)=(s.chat,s.id));

CREATE FUNCTION archive_reply_id(meta jsonb) RETURNS bigint LANGUAGE sql IMMUTABLE STRICT AS $$
    SELECT CASE WHEN pg_input_is_valid(meta->>'reply_id','bigint') THEN (meta->>'reply_id')::bigint END
$$;
CREATE INDEX message_reply_parent ON message(chat,archive_reply_id(metadata))
    WHERE NOT deleted AND metadata ? 'reply_id';
CREATE VIEW archive_reply AS
SELECT child.chat,child.id AS child,parent.id AS parent
FROM message child JOIN message parent ON parent.chat=child.chat AND parent.id=archive_reply_id(child.metadata)
    AND parent.origin_chat=child.origin_chat AND parent.id<>child.id
WHERE NOT child.deleted AND NOT parent.deleted AND child.metadata ? 'reply_id';

CREATE VIEW discussion_evidence AS
SELECT s.chat,s.id,s.version,s.sent_at,c.topic,c.summary
FROM ai_source s JOIN classification c USING(chat,id)
WHERE c.topic IS NOT NULL AND c.summary IS NOT NULL
UNION ALL
SELECT s.chat,s.id,s.version,s.sent_at,c.topic,
       concat('원문 #',link.parent,'에 대한 답장: ',left(s.body,500))
FROM archive_reply link JOIN ai_source s ON (s.chat,s.id)=(link.chat,link.child)
JOIN ai_source parent ON (parent.chat,parent.id)=(link.chat,link.parent)
JOIN classification c ON (c.chat,c.id)=(parent.chat,parent.id)
LEFT JOIN classification own ON (own.chat,own.id)=(s.chat,s.id)
WHERE own.topic IS NULL AND c.topic IS NOT NULL AND c.summary IS NOT NULL AND btrim(s.body)<>''
    AND s.sent_at::date=parent.sent_at::date;
