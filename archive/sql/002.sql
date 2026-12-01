CREATE TABLE ai_policy (role text PRIMARY KEY, model text NOT NULL, provider text NOT NULL,
    monthly_usd numeric NOT NULL CHECK(monthly_usd>=0), request_usd numeric NOT NULL CHECK(request_usd>0));
CREATE TABLE ai_limit (singleton boolean PRIMARY KEY CHECK(singleton), monthly_usd numeric NOT NULL CHECK(monthly_usd>=0));
CREATE TABLE ai_usage (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, role text NOT NULL,
    period date NOT NULL, amount numeric NOT NULL CHECK(amount>=0), settled boolean NOT NULL DEFAULT false);
CREATE TABLE daily_result (chat bigint, id bigint, version bigint NOT NULL, PRIMARY KEY(chat,id),
    FOREIGN KEY(chat,id) REFERENCES message ON DELETE CASCADE);
