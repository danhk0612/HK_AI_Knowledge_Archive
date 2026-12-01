ALTER TABLE message ADD COLUMN metadata jsonb;
ALTER TABLE message ADD COLUMN file_status text CHECK(file_status IN ('ready','unavailable'));
CREATE TABLE ingestion_cursor(chat bigint PRIMARY KEY REFERENCES connection(chat), position bigint NOT NULL);
CREATE TABLE retention(singleton boolean PRIMARY KEY CHECK(singleton), days integer CHECK(days>0));
INSERT INTO retention VALUES(true,NULL);
DROP TABLE discarded_file;
