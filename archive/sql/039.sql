ALTER TABLE installation ADD COLUMN site_name text CHECK (length(site_name) BETWEEN 1 AND 80);
