-- Governorate keys from places.yaml. Empty on a user: everywhere. Empty on a job: unknown.
ALTER TABLE users ADD COLUMN places text[] NOT NULL DEFAULT '{}';
ALTER TABLE users ADD COLUMN quiet boolean NOT NULL DEFAULT false;      -- nothing at night, Cairo time
ALTER TABLE jobs ADD COLUMN places text[] NOT NULL DEFAULT '{}';
ALTER TABLE jobs ADD COLUMN cleared boolean NOT NULL DEFAULT false;     -- an admin kept it despite reports
ALTER TABLE deliveries ADD COLUMN asked boolean NOT NULL DEFAULT false; -- the user pressed "latest": ignore quiet hours

CREATE TABLE saved (
    user_id  bigint NOT NULL REFERENCES users ON DELETE CASCADE,
    job_id   bigint NOT NULL REFERENCES jobs ON DELETE CASCADE,
    saved_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, job_id)
);

CREATE TABLE reports (
    user_id    bigint NOT NULL REFERENCES users ON DELETE CASCADE,
    job_id     bigint NOT NULL REFERENCES jobs ON DELETE CASCADE,
    reason     text NOT NULL CHECK (reason IN ('scam', 'closed', 'topic')),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, job_id)
);
CREATE INDEX reports_job ON reports (job_id);
