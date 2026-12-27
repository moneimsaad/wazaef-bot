-- "Apply for me": the subscriber's CV goes to the company of an ad. Closed until the admin opens it; testers come first.
ALTER TABLE users ADD COLUMN apply_trial boolean NOT NULL DEFAULT false;

CREATE TABLE apply_profiles (
    user_id    bigint PRIMARY KEY REFERENCES users ON DELETE CASCADE,
    data       jsonb NOT NULL,           -- the answers; "agreed" holds when the user consented
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE apply_requests (
    id         bigserial PRIMARY KEY,
    user_id    bigint NOT NULL REFERENCES users ON DELETE CASCADE,
    job_id     bigint NOT NULL REFERENCES jobs ON DELETE CASCADE,
    target     text NOT NULL,            -- the company's WhatsApp link or email
    message    text NOT NULL,            -- what the user approved, word for word
    data       jsonb NOT NULL DEFAULT '{}',  -- the profile as it was when they asked
    status     text NOT NULL DEFAULT 'draft'
               CHECK (status IN ('draft', 'new', 'sent', 'meeting', 'rejected', 'closed', 'unfit', 'cancelled')),
    meeting    text,
    coming     boolean,
    created_at timestamptz NOT NULL DEFAULT now(),
    asked_at   timestamptz,
    UNIQUE (user_id, job_id)
);
CREATE INDEX apply_requests_open ON apply_requests (id) WHERE status IN ('new', 'sent', 'meeting');
CREATE INDEX apply_requests_target ON apply_requests (target);
