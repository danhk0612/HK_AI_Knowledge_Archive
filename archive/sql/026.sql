ALTER TABLE attachment ADD COLUMN search_text text;
CREATE INDEX attachment_not_indexed ON attachment(object_key) WHERE search_text IS NULL;
