-- Who asked to be told when sending CVs to companies starts (cv.py).
ALTER TABLE users ADD COLUMN cv_notify_at timestamptz;
-- 'cv': the announcement, sent with its button and not to those who already pressed it.
ALTER TABLE broadcasts ADD COLUMN kind text CHECK (kind IN ('cv'));
