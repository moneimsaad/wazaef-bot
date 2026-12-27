-- An admin manages the bot and is no subscriber: no jobs, no cards, and not in any count.
ALTER TABLE users DROP CONSTRAINT users_state_check;
ALTER TABLE users ADD CONSTRAINT users_state_check CHECK (state IN ('active', 'stopped', 'blocked', 'admin'));
-- What 015 added to the admins' accounts goes with it.
DELETE FROM user_topics t USING followed f WHERE f.user_id = t.user_id AND f.domain = t.topic;
DROP TABLE followed;
ALTER TABLE users DROP COLUMN follow_all;
