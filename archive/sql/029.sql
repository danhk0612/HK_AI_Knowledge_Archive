ALTER TABLE installation ADD COLUMN previous_group bigint;

-- Group upgrades change the chat key and preserve all message keys and their references.
DO $$
DECLARE fk record;
BEGIN
    FOR fk IN SELECT conrelid::regclass AS child, conname, pg_get_constraintdef(oid) AS definition
        FROM pg_constraint WHERE contype='f' AND confrelid IN ('connection'::regclass,'message'::regclass)
        AND connamespace=(SELECT oid FROM pg_namespace WHERE nspname=current_schema())
    LOOP
        EXECUTE format('ALTER TABLE %s DROP CONSTRAINT %I, ADD CONSTRAINT %I %s ON UPDATE CASCADE',
                       fk.child,fk.conname,fk.conname,fk.definition);
    END LOOP;
END $$;
