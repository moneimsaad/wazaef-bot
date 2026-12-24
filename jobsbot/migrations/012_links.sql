-- A link of the bot for each place it is posted in: t.me/<bot>?start=<code>. users.source keeps the code.
CREATE TABLE links (
    id         serial PRIMARY KEY,
    code       text NOT NULL UNIQUE,             -- the id of a Facebook group, or g1, g2...
    name       text NOT NULL,
    starts     integer NOT NULL DEFAULT 0,       -- presses of Start, by new and old users
    hidden     boolean NOT NULL DEFAULT false,   -- off the list; its users keep its name
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX users_source ON users (source);
