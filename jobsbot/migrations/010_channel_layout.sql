-- Channel posts to put in the current layout (channel.py). NULL: nothing to do.
ALTER TABLE jobs ADD COLUMN restyle text CHECK (restyle IN ('waiting', 'done', 'failed'));
CREATE INDEX jobs_restyle ON jobs (id) WHERE restyle = 'waiting';
