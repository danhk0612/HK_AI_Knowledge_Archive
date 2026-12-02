CREATE TABLE member_profile (
    id bigint PRIMARY KEY REFERENCES member(id) ON DELETE CASCADE,
    name text NOT NULL
);
CREATE TABLE service_invite (
    singleton boolean PRIMARY KEY CHECK(singleton),
    token_hash text NOT NULL,
    group_url text NOT NULL,
    expires_at timestamptz NOT NULL
);
