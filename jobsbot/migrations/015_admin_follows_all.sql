-- An admin follows every domain that any subscriber chooses. Each is added once, so one the admin removes stays removed.
ALTER TABLE users ADD COLUMN follow_all boolean NOT NULL DEFAULT true;  -- read for admins only
CREATE TABLE followed (
    user_id bigint NOT NULL REFERENCES users ON DELETE CASCADE,
    domain  text NOT NULL,
    told    boolean NOT NULL DEFAULT false,
    PRIMARY KEY (user_id, domain)
);
