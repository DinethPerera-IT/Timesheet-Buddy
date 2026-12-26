ALTER TABLE users
    ADD COLUMN wa_last_in timestamptz;       -- WhatsApp allows ordinary messages for 24 hours after this

ALTER TABLE settings
    ADD COLUMN remind      boolean NOT NULL DEFAULT true,
    ADD COLUMN remind_at   time    NOT NULL DEFAULT '20:00',
    ADD COLUMN deliver     boolean NOT NULL DEFAULT true,
    ADD COLUMN deliver_at  time    NOT NULL DEFAULT '20:30',    -- on the last day of the fortnight
    ADD COLUMN file_format text    NOT NULL DEFAULT 'both' CHECK (file_format IN ('pdf', 'xlsx', 'both'));

-- Each reminder and timesheet that came due. The key means each can only happen once.
CREATE TABLE job_runs (
    user_id  bigint NOT NULL REFERENCES users ON DELETE CASCADE,
    kind     text NOT NULL CHECK (kind IN ('reminder', 'timesheet')),
    for_date date NOT NULL,                  -- the day asked about, or the fortnight's first day
    made_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, kind, for_date)
);

-- A copy of exactly what each timesheet said, so a later change can be noticed.
CREATE TABLE exports (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id    bigint NOT NULL REFERENCES users ON DELETE CASCADE,
    start_date date NOT NULL,
    data       jsonb NOT NULL,
    made_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON exports (user_id, start_date, id DESC);

ALTER TABLE outbox
    ADD COLUMN once       boolean NOT NULL DEFAULT false,  -- better to skip than to send twice
    ADD COLUMN started_at timestamptz,
    ADD COLUMN expires_at timestamptz;                     -- pointless after this

UPDATE users SET wa_last_in = (SELECT max(received_at) FROM message_log WHERE user_id = users.id)
WHERE wa_user_id IS NOT NULL;
