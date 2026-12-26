-- The files of the last delivery, for the user to get again at any time. "result" is only what the admin prepares.
ALTER TABLE cv_orders ADD COLUMN files jsonb NOT NULL DEFAULT '[]';
UPDATE cv_orders SET files = result WHERE status = 'done';
