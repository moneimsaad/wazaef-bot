-- Guided setup (setup.py). NULL: finished. 1-6: the step on screen (6 is the review).
-- 11-15: editing step 1-5 from the review. Negative: put aside, to finish later.
ALTER TABLE users ADD COLUMN setup smallint;             -- people already here are not asked
ALTER TABLE users ALTER COLUMN setup SET DEFAULT 1;

-- Years of experience replace the yes/no choice. NULL: not said.
ALTER TABLE users ADD COLUMN experience smallint;        -- the most years a job may ask for
UPDATE users SET experience = 0 WHERE no_experience;
ALTER TABLE users DROP COLUMN no_experience;
ALTER TABLE jobs ADD COLUMN min_years smallint;          -- the fewest years the ad asks for
UPDATE jobs SET min_years = 1 WHERE 'exp' = ANY(traits);
