-- Who the subscribers are, as Telegram shows them, for the admin's list.
ALTER TABLE users ADD COLUMN name text, ADD COLUMN username text;

-- Membership of the public channel, and the card that invites whoever is not in it (invite.py).
ALTER TABLE users
    ADD COLUMN in_channel     boolean,      -- NULL: not known yet
    ADD COLUMN checked_at     timestamptz,
    ADD COLUMN invited_at     timestamptz,
    ADD COLUMN invite_count   integer NOT NULL DEFAULT 0,
    ADD COLUMN invite_message bigint;       -- the last card, removed before the next one

-- What admins change from inside the bot.
CREATE TABLE options (name text PRIMARY KEY, value integer NOT NULL);
