-- Experience is several choices now (traits.EXPERIENCE), each one the jobs that ask for just that much. Empty: any.
-- It was one upper limit, so it becomes that choice and the ones below it: everyone keeps getting the same jobs.
ALTER TABLE users ALTER COLUMN experience TYPE smallint[] USING CASE
    WHEN experience IS NULL THEN '{}' WHEN experience >= 99 THEN '{0,2,5,99}' WHEN experience >= 5 THEN '{0,2,5}'
    WHEN experience >= 1 THEN '{0,2}' ELSE '{0}' END::smallint[];
ALTER TABLE users ALTER COLUMN experience SET DEFAULT '{}', ALTER COLUMN experience SET NOT NULL;
-- "Needs experience" without a number was kept as 1 year. It suits anyone with experience, so it is unknown now.
UPDATE jobs SET min_years = NULL WHERE min_years = 1;
