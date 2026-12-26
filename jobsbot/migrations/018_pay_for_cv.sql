-- This transfer pays for the CV that waits: once it is approved, the order is placed by itself.
ALTER TABLE topups ADD COLUMN for_cv boolean NOT NULL DEFAULT false;
