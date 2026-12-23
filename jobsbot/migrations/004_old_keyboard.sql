-- Telegram keeps showing a bottom keyboard until the bot removes it, so remember who still has the old one.
ALTER TABLE users ADD COLUMN old_keyboard boolean NOT NULL DEFAULT false;
UPDATE users SET old_keyboard = true;
