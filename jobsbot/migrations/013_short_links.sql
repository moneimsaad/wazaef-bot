-- Links end with a short number: ?start=01. The Facebook id a link had before still works, as its alias.
ALTER TABLE links ADD COLUMN alias text UNIQUE;
UPDATE links SET alias = code;
UPDATE links SET code = CASE WHEN id < 10 THEN '0' ELSE '' END || id;
UPDATE users u SET source = l.code FROM links l WHERE u.source = l.alias;
