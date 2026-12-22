ALTER TABLE users
    ADD COLUMN wa_user_id   text UNIQUE,     -- WhatsApp's own ID for this person. Always sent
    ADD COLUMN wa_phone     text,            -- can be missing if they use a WhatsApp username
    ADD COLUMN wa_linked_at timestamptz,     -- also when they agreed to get messages
    ADD COLUMN wa_stopped   boolean NOT NULL DEFAULT false;

-- One short-lived code per person, stored as a hash.
CREATE TABLE wa_codes (
    user_id    bigint PRIMARY KEY REFERENCES users ON DELETE CASCADE,
    code_hash  bytea NOT NULL UNIQUE,
    expires_at timestamptz NOT NULL
);

-- Half-finished entries, and which day a fix like "finish 5:30" is about.
CREATE TABLE conversations (
    user_id    bigint PRIMARY KEY REFERENCES users ON DELETE CASCADE,
    day        date,
    draft      jsonb NOT NULL DEFAULT '{}',
    asking     boolean NOT NULL DEFAULT false,
    last_day   date,
    updated_at timestamptz NOT NULL DEFAULT now()
);

-- Every incoming message is stored here before Meta is told it arrived.
-- The unique ID means a repeat delivery is ignored.
CREATE TABLE message_log (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    wa_message_id text NOT NULL UNIQUE,
    user_id       bigint REFERENCES users ON DELETE CASCADE,
    message       jsonb,                     -- cleared after 30 days
    received_at   timestamptz NOT NULL DEFAULT now(),
    attempts      smallint NOT NULL DEFAULT 0,
    done_at       timestamptz
);
CREATE INDEX ON message_log (id) WHERE done_at IS NULL;

-- Replies are saved together with the change they describe, then sent.
CREATE TABLE outbox (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id    bigint REFERENCES users ON DELETE CASCADE,
    body       jsonb,                        -- cleared after 30 days
    attempts   smallint NOT NULL DEFAULT 0,
    next_at    timestamptz NOT NULL DEFAULT now(),
    done_at    timestamptz,
    failed     boolean NOT NULL DEFAULT false
);
CREATE INDEX ON outbox (next_at) WHERE done_at IS NULL;
