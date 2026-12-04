ALTER TABLE ai_limit ALTER COLUMN monthly_usd DROP NOT NULL;
ALTER TABLE ai_policy ALTER COLUMN monthly_usd DROP NOT NULL,
                      ALTER COLUMN request_usd DROP NOT NULL;
ALTER TABLE ai_usage ALTER COLUMN amount DROP NOT NULL;
