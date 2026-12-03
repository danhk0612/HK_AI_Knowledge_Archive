ALTER TABLE bot_source ADD COLUMN memo text NOT NULL DEFAULT '' CHECK (char_length(memo)<=500);
