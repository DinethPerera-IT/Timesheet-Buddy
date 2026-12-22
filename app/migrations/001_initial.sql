CREATE TABLE users (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    email         text NOT NULL UNIQUE CHECK (email = lower(email)),
    password_hash text NOT NULL,
    name          text NOT NULL DEFAULT '',
    initials      text NOT NULL DEFAULT '',
    created_at    timestamptz NOT NULL DEFAULT now()
);

-- A row here means the person has finished the setup form.
CREATE TABLE settings (
    user_id           bigint PRIMARY KEY REFERENCES users ON DELETE CASCADE,
    fortnight_start   date NOT NULL,          -- first day of any one fortnight
    tracking_from     date NOT NULL,          -- days before this are not "missing"
    days_never_worked smallint[] NOT NULL DEFAULT '{}'   -- 0 = Monday
);

-- One row per person per date. No row means the day has not been logged.
-- The CHECK repeats the hours rules, so even a bug in the app can't save a bad shift.
CREATE TABLE shifts (
    user_id     bigint NOT NULL REFERENCES users ON DELETE CASCADE,
    work_date   date NOT NULL,
    status      text NOT NULL CHECK (status IN ('worked', 'off')),
    start_time  time,
    lunch_start time,
    lunch_end   time,
    finish_time time,
    PRIMARY KEY (user_id, work_date),
    CHECK (
        (status = 'off' AND num_nonnulls(start_time, lunch_start, lunch_end, finish_time) = 0)
        OR (status = 'worked'
            AND start_time IS NOT NULL AND finish_time IS NOT NULL AND start_time < finish_time
            AND (num_nonnulls(lunch_start, lunch_end) = 0
                 OR (num_nonnulls(lunch_start, lunch_end) = 2
                     AND start_time <= lunch_start AND lunch_start < lunch_end
                     AND lunch_end <= finish_time)))
    )
);

-- Every change, never edited. NULL means "not logged".
CREATE TABLE shift_history (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id    bigint NOT NULL REFERENCES users ON DELETE CASCADE,
    work_date  date NOT NULL,
    old_value  jsonb,
    new_value  jsonb,
    source     text NOT NULL CHECK (source IN ('website', 'whatsapp', 'import', 'undo')),
    changed_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON shift_history (user_id, work_date, id DESC);

-- Only hashes of secrets are stored, so a leaked database can't be used to log in.
CREATE TABLE sessions (
    token_hash bytea PRIMARY KEY,
    user_id    bigint NOT NULL REFERENCES users ON DELETE CASCADE,
    csrf       text NOT NULL,
    expires_at timestamptz NOT NULL
);
CREATE TABLE invites (
    token_hash bytea PRIMARY KEY,
    expires_at timestamptz NOT NULL,
    used_at    timestamptz
);
CREATE TABLE password_resets (
    token_hash bytea PRIMARY KEY,
    user_id    bigint NOT NULL REFERENCES users ON DELETE CASCADE,
    expires_at timestamptz NOT NULL
);
CREATE TABLE attempts (
    key text NOT NULL,
    at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON attempts (key, at);
