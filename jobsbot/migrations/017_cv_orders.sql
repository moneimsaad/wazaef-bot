-- A CV is an order now: the admin writes it by hand and delivers it through the bot.
ALTER TABLE cvs DROP COLUMN paid_at, DROP COLUMN paid_name;  -- cvs holds the answers until they are ordered

CREATE TABLE cv_orders (
    id         bigserial PRIMARY KEY,
    user_id    bigint NOT NULL,                    -- a paid order outlives the account until it is delivered
    price      int NOT NULL,
    data       jsonb NOT NULL,
    result     jsonb NOT NULL DEFAULT '[]',        -- [chat, message] of each file the admin sent, before delivery
    status     text NOT NULL DEFAULT 'new' CHECK (status IN ('new', 'working', 'done', 'cancelled')),
    created_at timestamptz NOT NULL DEFAULT now(),
    done_at    timestamptz
);
CREATE INDEX cv_orders_user ON cv_orders (user_id, id DESC);
CREATE INDEX cv_orders_open ON cv_orders (id) WHERE status IN ('new', 'working');

ALTER TABLE ledger DROP CONSTRAINT ledger_kind_check;
ALTER TABLE ledger ADD CONSTRAINT ledger_kind_check CHECK (kind IN ('cash', 'stars', 'cv', 'refund', 'back'));
