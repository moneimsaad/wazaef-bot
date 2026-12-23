-- What an ad says about experience and working time (traits.py). Empty: it says nothing.
ALTER TABLE jobs ADD COLUMN traits text[] NOT NULL DEFAULT '{}';
ALTER TABLE users ADD COLUMN no_experience boolean NOT NULL DEFAULT false;  -- hide ads that ask for experience
ALTER TABLE users ADD COLUMN work text[] NOT NULL DEFAULT '{}';             -- wanted: part, remote, student
ALTER TABLE users ADD COLUMN work_strict boolean NOT NULL DEFAULT false;    -- only ads that say so
