CREATE TABLE ai_gateway (
    gateway text PRIMARY KEY CHECK(gateway IN ('openai','openrouter')),
    enabled boolean NOT NULL,
    key_source text NOT NULL CHECK(key_source IN ('environment','web','none')),
    secret bytea,
    CHECK((key_source='web') = (secret IS NOT NULL))
);
