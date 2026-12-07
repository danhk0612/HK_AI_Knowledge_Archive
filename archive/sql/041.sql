ALTER TABLE analysis_control
    ADD COLUMN interval_minutes integer CHECK (interval_minutes >= 0),
    ADD COLUMN next_run_at timestamptz;

CREATE FUNCTION wake_immediate_analysis() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM analysis_control WHERE ready AND interval_minutes=0) THEN
        PERFORM pg_notify('archive_analysis', '');
    END IF;
    RETURN NULL;
END $$;

CREATE TRIGGER wake_immediate_analysis AFTER INSERT OR UPDATE OF version,file_status ON message
FOR EACH ROW WHEN (NOT NEW.deleted AND NEW.analysis_queue='daily')
EXECUTE FUNCTION wake_immediate_analysis();
