-- Jobs the user says they applied for.
CREATE TABLE applications (
    user_id    bigint NOT NULL REFERENCES users ON DELETE CASCADE,
    job_id     bigint NOT NULL REFERENCES jobs ON DELETE CASCADE,
    applied_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, job_id)
);
