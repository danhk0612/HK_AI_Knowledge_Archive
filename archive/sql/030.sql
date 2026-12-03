-- Each Telegram peer owns a disjoint range of live archive message IDs.
CREATE TABLE telegram_group_history (
    chat bigint PRIMARY KEY,
    message_offset bigint UNIQUE NOT NULL,
    original_group bigint NOT NULL
);
INSERT INTO telegram_group_history SELECT previous_group,0,previous_group FROM installation WHERE previous_group IS NOT NULL;
INSERT INTO telegram_group_history SELECT selected_chat,2305843009213693952,previous_group FROM installation
    WHERE previous_group IS NOT NULL;

CREATE FUNCTION same_telegram_group(a bigint,b bigint) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT a=b OR EXISTS (SELECT 1 FROM telegram_group_history x JOIN telegram_group_history y USING(original_group)
        WHERE x.chat=a AND y.chat=b)
$$;

ALTER TABLE message ADD COLUMN origin_chat bigint;
UPDATE message SET origin_chat=CASE WHEN i.previous_group IS NOT NULL AND message.id<2305843009213693952
    THEN i.previous_group WHEN i.previous_group IS NOT NULL AND message.id>=4611686018427387904
    THEN i.previous_group ELSE message.chat END FROM installation i;
CREATE FUNCTION assign_origin_chat() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.origin_chat := coalesce(NEW.origin_chat,NEW.chat);
    RETURN NEW;
END $$;
CREATE TRIGGER message_origin BEFORE INSERT ON message FOR EACH ROW EXECUTE FUNCTION assign_origin_chat();
ALTER TABLE service_consent ADD COLUMN group_accepted timestamptz DEFAULT '-infinity';
