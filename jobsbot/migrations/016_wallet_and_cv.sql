-- The question whose typed answer the bot waits for: "cv", "pay:sender:7", ... (cvmake.py, wallet.py)
ALTER TABLE users ADD COLUMN waiting text;

CREATE TABLE cvs (
    user_id    bigint PRIMARY KEY REFERENCES users ON DELETE CASCADE,
    step       text NOT NULL,
    data       jsonb NOT NULL,
    paid_at    timestamptz,
    paid_name  text,
    updated_at timestamptz NOT NULL DEFAULT now()
);

-- Money outlives the account, so nothing here refers to users. Whole Egyptian pounds.
-- A balance is the sum of its entries, and entries are never changed.
CREATE TABLE ledger (
    id      bigserial PRIMARY KEY,
    user_id bigint NOT NULL,
    amount  int NOT NULL CHECK (amount <> 0),
    kind    text NOT NULL CHECK (kind IN ('cash', 'stars', 'cv', 'refund')),
    ref     text NOT NULL UNIQUE,                  -- what caused it: the same thing never counts twice
    stars   int,
    at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ledger_user ON ledger (user_id, id DESC);

CREATE TABLE topups (
    id         bigserial PRIMARY KEY,
    user_id    bigint NOT NULL,
    method     text NOT NULL CHECK (method IN ('wallet', 'instapay')),
    amount     int NOT NULL CHECK (amount > 0),
    sender     text,
    photo      text,
    photo_uid  text,
    status     text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'pending', 'approved', 'rejected', 'cancelled')),
    decided_by bigint,
    created_at timestamptz NOT NULL DEFAULT now(),
    decided_at timestamptz
);
CREATE UNIQUE INDEX topups_one_at_a_time ON topups (user_id) WHERE status IN ('open', 'pending');
CREATE INDEX topups_waiting ON topups (id) WHERE status = 'pending';

CREATE TABLE pay_to (method text PRIMARY KEY, account text NOT NULL);  -- where subscribers transfer to
