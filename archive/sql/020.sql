CREATE TABLE analysis_control (
    singleton boolean PRIMARY KEY CHECK(singleton),
    ready boolean NOT NULL DEFAULT false,
    auto_resume boolean NOT NULL DEFAULT false
);
INSERT INTO analysis_control(singleton) VALUES(true);
ALTER TABLE message ADD COLUMN analysis_queue text NOT NULL DEFAULT 'held'
    CHECK(analysis_queue IN ('held','daily','requested'));

CREATE FUNCTION assign_analysis_queue() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE online boolean;
BEGIN
    SELECT ready INTO online FROM analysis_control WHERE singleton FOR SHARE;
    IF NOT online THEN
        NEW.analysis_queue := 'held';
    ELSIF TG_OP='INSERT' THEN
        NEW.analysis_queue := 'daily';
    ELSE
        NEW.analysis_queue := OLD.analysis_queue;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER message_analysis_queue BEFORE INSERT OR UPDATE OF version ON message
FOR EACH ROW EXECUTE FUNCTION assign_analysis_queue();

CREATE VIEW pending_analysis AS
SELECT s.*, m.analysis_queue FROM ai_source s JOIN message m USING(chat,id)
LEFT JOIN daily_result d ON (s.chat,s.id)=(d.chat,d.id)
WHERE (s.body<>'' OR s.file_status='ready') AND d.version IS DISTINCT FROM s.version;
