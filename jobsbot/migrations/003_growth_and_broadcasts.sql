ALTER TABLE users ADD COLUMN source text;  -- the first link that brought them: t.me/bot?start=<source>

CREATE TABLE broadcasts (
    id           bigserial PRIMARY KEY,
    from_chat_id bigint NOT NULL,   -- the admin's chat that holds the message to copy
    message_id   bigint NOT NULL,
    status       text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'sending', 'stopped', 'done')),
    created_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE broadcast_deliveries (
    user_id         bigint NOT NULL REFERENCES users ON DELETE CASCADE,
    broadcast_id    bigint NOT NULL REFERENCES broadcasts ON DELETE CASCADE,
    status          text NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'sending', 'sent', 'failed', 'cancelled')),
    attempts        int NOT NULL DEFAULT 0,
    next_attempt_at timestamptz NOT NULL DEFAULT now(),
    lease_until     timestamptz,
    sent_at         timestamptz,
    last_error      text,
    PRIMARY KEY (user_id, broadcast_id)
);
CREATE INDEX broadcast_due ON broadcast_deliveries (next_attempt_at) WHERE status = 'pending';
CREATE INDEX broadcast_one ON broadcast_deliveries (broadcast_id, status);
