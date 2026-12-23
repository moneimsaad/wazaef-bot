CREATE TABLE users (
    id              bigint PRIMARY KEY,              -- Telegram user id
    state           text NOT NULL DEFAULT 'active' CHECK (state IN ('active', 'stopped', 'blocked')),
    include_general boolean NOT NULL DEFAULT false,  -- a specialty choice also gets jobs known only by domain
    next_send_at    timestamptz NOT NULL DEFAULT now(),
    created_at      timestamptz NOT NULL DEFAULT now()
);

-- topic is a path in taxonomy.yaml: "f9" is a whole domain, "f9.s1" a specialty,
-- "f9.s1.c1" a branch. An item and its ancestor are never stored together, and an
-- empty selection means nothing at all, never "the whole domain".
CREATE TABLE user_topics (
    user_id bigint NOT NULL REFERENCES users ON DELETE CASCADE,
    topic   text NOT NULL,
    PRIMARY KEY (user_id, topic)
);

CREATE TABLE jobs (
    id                bigserial PRIMARY KEY,
    source_chat_id    bigint NOT NULL,
    source_message_id bigint NOT NULL,
    source_url        text,
    body              text NOT NULL,
    contacts          text[] NOT NULL DEFAULT '{}',
    fingerprint       text NOT NULL,
    status            text NOT NULL CHECK (status IN ('published', 'review', 'duplicate', 'rejected', 'archived')),
    review_reason     text,
    posted_at         timestamptz NOT NULL,
    published_at      timestamptz,
    created_at        timestamptz NOT NULL DEFAULT now(),
    UNIQUE (source_chat_id, source_message_id)
);
CREATE INDEX jobs_fingerprint ON jobs (fingerprint, created_at);
CREATE INDEX jobs_review ON jobs (id) WHERE status = 'review';

-- A topic without a dot is a job whose domain is known but specialty is not.
CREATE TABLE job_topics (
    job_id bigint NOT NULL REFERENCES jobs ON DELETE CASCADE,
    topic  text NOT NULL,
    PRIMARY KEY (job_id, topic)
);

CREATE TABLE deliveries (
    user_id         bigint NOT NULL REFERENCES users ON DELETE CASCADE,
    job_id          bigint NOT NULL REFERENCES jobs ON DELETE CASCADE,
    status          text NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'sending', 'sent', 'failed', 'cancelled', 'expired')),
    attempts        int NOT NULL DEFAULT 0,
    next_attempt_at timestamptz NOT NULL DEFAULT now(),
    lease_until     timestamptz,
    sent_at         timestamptz,
    last_error      text,
    PRIMARY KEY (user_id, job_id)                    -- one job reaches a user once
);
CREATE INDEX deliveries_due ON deliveries (next_attempt_at) WHERE status = 'pending';
CREATE INDEX deliveries_leased ON deliveries (lease_until) WHERE status = 'sending';
CREATE INDEX deliveries_job ON deliveries (job_id);

-- How far the public page of each channel has been read.
CREATE TABLE web_cursor (
    chat_id bigint PRIMARY KEY,
    last_id bigint NOT NULL,
    read_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE heartbeat (
    id   int PRIMARY KEY CHECK (id = 1),
    at   timestamptz NOT NULL
);
