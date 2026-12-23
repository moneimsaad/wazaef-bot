-- "محاسبة #12": every published job takes the next number of each of its domains, the same for all users.
CREATE TABLE job_numbers (
    job_id bigint NOT NULL REFERENCES jobs ON DELETE CASCADE,
    domain text NOT NULL,
    number int NOT NULL,
    PRIMARY KEY (job_id, domain),
    UNIQUE (domain, number)
);
CREATE TABLE domain_counters (domain text PRIMARY KEY, last int NOT NULL);

INSERT INTO job_numbers
SELECT id, domain, row_number() OVER (PARTITION BY domain ORDER BY posted_at, id)
FROM (SELECT DISTINCT j.id, j.posted_at, split_part(t.topic, '.', 1) AS domain
      FROM jobs j JOIN job_topics t ON t.job_id = j.id WHERE j.published_at IS NOT NULL) AS published;
INSERT INTO domain_counters SELECT domain, max(number) FROM job_numbers GROUP BY domain;

-- How old the ad already was when the channel posted it ("نزل: من 3 ساعات").
ALTER TABLE jobs ADD COLUMN ad_age interval NOT NULL DEFAULT '0';
