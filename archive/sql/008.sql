ALTER TABLE ai_policy ADD COLUMN gateway text NOT NULL DEFAULT 'openrouter'
    CHECK (gateway IN ('openrouter','openai'));
