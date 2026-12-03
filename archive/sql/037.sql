CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;
CREATE INDEX msg_newest ON message(coalesce(sent_at,'-infinity'::timestamptz) DESC,id DESC) WHERE NOT deleted;
CREATE INDEX msg_oldest ON message(coalesce(sent_at,'infinity'::timestamptz),id) WHERE NOT deleted;
CREATE INDEX msg_author_date ON message(author,coalesce(sent_at,'-infinity'::timestamptz) DESC,id DESC) WHERE NOT deleted;
CREATE INDEX msg_author_label ON message(author,id DESC) WHERE NOT deleted AND metadata->>'sender' IS NOT NULL;
CREATE INDEX msg_kind ON message(kind) WHERE NOT deleted;
CREATE INDEX file_message ON attachment(chat,id);
CREATE INDEX msg_body_trgm ON message USING gin(lower(body) gin_trgm_ops) WHERE NOT deleted;
CREATE FUNCTION archive_bigrams(value text) RETURNS text[] LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE AS $$
    SELECT ARRAY(SELECT pair[1] FROM regexp_matches(lower(value),'(..)','g') pair
                 UNION SELECT pair[1] FROM regexp_matches(substr(lower(value),2),'(..)','g') pair)
$$;
CREATE INDEX msg_body_pairs ON message USING gin(archive_bigrams(body)) WHERE NOT deleted;
CREATE FUNCTION file_search_text(name text, content text) RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$ SELECT name || ' ' || coalesce(content,'') $$;
CREATE INDEX attachment_text_trgm ON attachment USING gin(lower(file_search_text(filename,search_text)) gin_trgm_ops);
CREATE INDEX attachment_text_pairs ON attachment USING gin(archive_bigrams(file_search_text(filename,search_text)));

CREATE TABLE attachment_passage (
    object_key uuid REFERENCES attachment ON DELETE CASCADE, pos integer, body text NOT NULL,
    PRIMARY KEY(object_key,pos)
);
CREATE FUNCTION archive_passages(content text) RETURNS TABLE(pos integer,body text)
LANGUAGE sql IMMUTABLE STRICT AS $$
    SELECT row_number() OVER(ORDER BY section,offset_char)::integer,
           concat_ws(E'\n',CASE WHEN offset_char>1 THEN substring(part from '^\[[^\n]{1,120}\]') END,
                     substring(part from offset_char for 1200))
    FROM regexp_split_to_table(content,E'\n(?=\\[(PDF [0-9]+쪽|시트 [0-9]+|슬라이드 [0-9]+)\\])')
         WITH ORDINALITY AS sections(part,section)
    CROSS JOIN LATERAL generate_series(1,length(part),1024) offset_char
$$;
CREATE FUNCTION refresh_attachment_passages() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP='UPDATE' AND NEW.search_text IS NOT DISTINCT FROM OLD.search_text THEN RETURN NEW; END IF;
    DELETE FROM attachment_passage WHERE object_key=NEW.object_key;
    INSERT INTO attachment_passage SELECT NEW.object_key,p.* FROM archive_passages(NEW.search_text) p;
    RETURN NEW;
END $$;
CREATE TRIGGER attachment_passages AFTER INSERT OR UPDATE OF search_text ON attachment
FOR EACH ROW EXECUTE FUNCTION refresh_attachment_passages();
INSERT INTO attachment_passage SELECT a.object_key,p.* FROM attachment a CROSS JOIN LATERAL archive_passages(a.search_text) p;
ANALYZE message;
ANALYZE attachment;
ANALYZE attachment_passage;
