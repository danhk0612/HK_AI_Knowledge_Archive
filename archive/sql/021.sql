ALTER TABLE message DROP CONSTRAINT message_analysis_queue_check;
ALTER TABLE message ADD CONSTRAINT message_analysis_queue_check
    CHECK(analysis_queue IN ('held','daily','requested','review'));
