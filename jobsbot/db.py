"""All SQL lives here."""
import json
import secrets
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import asyncpg

from .taxonomy import Taxonomy

INSTANCE_LOCK = 7_301_001
MIGRATION_LOCK = 7_301_002
INGEST_LOCK = 7_301_003
LEASE_SECONDS = 180

# Does job topic jt.topic suit the choice ut.topic of user u?
# - the job is at or below the choice: "محاسبة" gets every accounting job;
# - the job is above it: a React choice gets front-end jobs that name no framework,
#   but a job known only by domain goes to specialists only if they asked for it.
MATCH = """(starts_with(jt.topic || '.', ut.topic || '.')
            OR (starts_with(ut.topic, jt.topic || '.') AND (jt.topic LIKE '%.%' OR u.include_general)))"""

# Does the place of job j suit user u? Unknown places are sent rather than lost.
PLACE = "(u.places = '{}' OR j.places = '{}' OR 'remote' = ANY(j.places) OR u.places && j.places)"
# Does job j suit what user u said about experience and working time? An ad that says
# nothing passes, unless the user wants only ads that state it. An ad that needs experience without
# saying how much suits everyone but those who chose "none" alone.
WORK = """((u.experience = '{}'
            OR CASE WHEN j.min_years IS NULL THEN NOT 'exp' = ANY(j.traits) OR u.experience <> '{0}'
                    ELSE (CASE WHEN j.min_years = 0 THEN 0 WHEN j.min_years <= 2 THEN 2
                               WHEN j.min_years <= 5 THEN 5 ELSE 99 END) = ANY(u.experience) END)
           AND (u.work = '{}' OR u.work && j.traits OR NOT u.work_strict AND NOT 'full' = ANY(j.traits)))"""
# Nothing interrupts a new user during the guided setup. Whoever leaves it halfway is served after an hour.
SETTLED = "(u.setup IS NULL OR u.setup < 0 OR u.created_at < now() - interval '1 hour')"
INVITE_HOURS = (10, 22)  # Cairo time: cards that invite to the channel go out only between these
QUIET_NOW = "extract(hour FROM now() AT TIME ZONE 'Africa/Cairo') NOT BETWEEN 8 AND 22"  # 23:00 to 08:00

# What the message of job j needs. Each number is "domain number mine|other", for user {user}.
CARD = """j.id AS job_id, j.body, j.contacts, j.source_url, j.posted_at, j.ad_age, j.places,
    ARRAY(SELECT topic FROM job_topics WHERE job_id = j.id ORDER BY topic) AS topics,
    ARRAY(SELECT concat_ws(' ', n.domain, n.number, CASE WHEN EXISTS (
              SELECT 1 FROM user_topics WHERE user_id = {user} AND split_part(topic, '.', 1) = n.domain
          ) THEN 'mine' ELSE 'other' END)
          FROM job_numbers n WHERE n.job_id = j.id ORDER BY n.domain) AS numbers"""

# Published, still fresh jobs that suit user $1 and did not reach them. $2 = days.
UNSEEN = f"""FROM jobs j JOIN users u ON u.id = $1
    LEFT JOIN deliveries d ON d.job_id = j.id AND d.user_id = $1
    WHERE j.status = 'published' AND j.published_at > now() - make_interval(days => $2)
      AND u.state = 'active' AND {PLACE} AND {WORK}
      AND (d.job_id IS NULL OR d.status = 'cancelled' OR d.status = 'pending' AND u.quiet AND NOT d.asked)
      AND EXISTS (SELECT 1 FROM job_topics jt JOIN user_topics ut ON ut.user_id = $1 AND {MATCH}
                  WHERE jt.job_id = j.id)"""


# Jobs posted today, Cairo time, that suit user $1: what they received already, and what they did not.
TODAY = f"""FROM jobs j JOIN users u ON u.id = $1 JOIN job_topics jt ON jt.job_id = j.id
    JOIN user_topics ut ON ut.user_id = u.id AND {MATCH}
    WHERE j.status = 'published' AND {PLACE} AND {WORK}
      AND j.posted_at >= date_trunc('day', now() AT TIME ZONE 'Africa/Cairo') AT TIME ZONE 'Africa/Cairo'"""

INVITES_PER_DAY = 3
AUDIENCE = "u.state = 'active' AND (b.kind IS NULL OR u.cv_notify_at IS NULL)"  # of broadcast b
PEOPLE = {
    "all": "state = 'active'", "in": "state = 'active' AND in_channel", "out": "state = 'active' AND NOT in_channel",
    "gone": "state IN ('stopped', 'blocked')",
}


@dataclass(frozen=True)
class NewJob:
    chat_id: int
    message_id: int
    url: str | None
    body: str
    contacts: list[str]
    fingerprint: str
    topics: set[str]
    review_reason: str | None
    posted_at: datetime
    places: list[str]
    traits: list[str]
    min_years: int | None
    ad_age: timedelta
    restyle: bool = False


class Database:
    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool
        self.admins: frozenset[int] = frozenset()  # they manage the bot, and are no subscribers

    @classmethod
    async def connect(cls, dsn: str, **kwargs) -> "Database":
        return cls(await asyncpg.create_pool(dsn, min_size=1, max_size=12, command_timeout=30, **kwargs))

    async def close(self) -> None:
        await self.pool.close()

    async def migrate(self) -> None:
        async with self.pool.acquire() as con, con.transaction():
            await con.execute("SELECT pg_advisory_xact_lock($1)", MIGRATION_LOCK)
            await con.execute("CREATE TABLE IF NOT EXISTS migrations (name text PRIMARY KEY)")
            done = {r["name"] for r in await con.fetch("SELECT name FROM migrations")}
            for path in sorted((Path(__file__).parent / "migrations").glob("*.sql")):
                if path.name not in done:
                    await con.execute(path.read_text(encoding="utf-8"))
                    await con.execute("INSERT INTO migrations VALUES ($1)", path.name)

    # ---- users ----

    async def set_admins(self, admins: Iterable[int]) -> None:
        """Take the admins out of the subscribers. Someone who is no admin any more has to press Start again."""
        self.admins = frozenset(admins)
        async with self.pool.acquire() as con, con.transaction():
            await con.execute("UPDATE users SET state = 'stopped' WHERE state = 'admin' AND id <> ALL($1::bigint[])", list(self.admins))
            for r in await con.fetch(
                    "UPDATE users SET state = 'admin', setup = NULL WHERE id = ANY($1::bigint[]) AND state <> 'admin' RETURNING id",
                    list(self.admins)):
                await self._cancel_pending(con, r["id"])

    async def _add(self, con, user_id: int, source: str | None = None) -> None:
        admin = user_id in self.admins
        await con.execute(
            "INSERT INTO users (id, source, state, setup) VALUES ($1, $2, $3, $4) ON CONFLICT DO NOTHING",
            user_id, None if admin else source, "admin" if admin else "active", None if admin else 1)

    async def activate(self, user_id: int) -> None:
        """Register or resume. Whatever was queued before a pause stays cancelled."""
        async with self.pool.acquire() as con, con.transaction():
            await self._add(con, user_id)
            old = await con.fetchval("SELECT state FROM users WHERE id = $1 FOR UPDATE", user_id)
            if old not in ("active", "admin"):
                await self._cancel_pending(con, user_id)
                await con.execute("UPDATE users SET state = 'active' WHERE id = $1", user_id)

    async def deactivate(self, user_id: int, state: str = "stopped") -> None:
        async with self.pool.acquire() as con, con.transaction():
            await con.execute("UPDATE users SET state = $2 WHERE id = $1 AND state <> 'admin'", user_id, state)
            await self._cancel_pending(con, user_id)

    @staticmethod
    async def _cancel_pending(con, user_id: int) -> None:
        await con.execute(
            "UPDATE deliveries SET status = 'cancelled' WHERE user_id = $1 AND status = 'pending'", user_id
        )
        await con.execute(
            "UPDATE broadcast_deliveries SET status = 'cancelled' WHERE user_id = $1 AND status = 'pending'", user_id
        )

    async def user(self, user_id: int) -> asyncpg.Record:
        """The user's row, created on first contact so any button or command works."""
        await self._add(self.pool, user_id)
        return await self.pool.fetchrow("SELECT * FROM users WHERE id = $1", user_id)

    async def register(self, user_id: int, source: str | None) -> None:
        """Remember what brought a new user. Someone already known keeps their first source."""
        await self._add(self.pool, user_id, source)

    async def take_old_keyboard(self, user_id: int) -> bool:
        """True once for a user who still has the bottom keyboard of an older version."""
        return bool(await self.pool.fetchval(
            "UPDATE users SET old_keyboard = false WHERE id = $1 AND old_keyboard RETURNING true", user_id
        ))

    async def delete_user(self, user_id: int) -> None:
        """Money entries stay, without the number and the picture of the transfers already decided."""
        await self.pool.execute("DELETE FROM users WHERE id = $1", user_id)
        await self.pool.execute("UPDATE topups SET status = 'cancelled' WHERE user_id = $1 AND status = 'open'", user_id)
        await self.pool.execute(
            "UPDATE topups SET sender = NULL, photo = NULL WHERE user_id = $1 AND status <> 'pending'", user_id)
        await self.forget_orders()

    async def toggle_general(self, user_id: int) -> None:
        await self.pool.execute("UPDATE users SET include_general = NOT include_general WHERE id = $1", user_id)

    async def topics(self, user_id: int) -> set[str]:
        return {r["topic"] for r in await self.pool.fetch("SELECT topic FROM user_topics WHERE user_id = $1", user_id)}

    async def change_topics(self, user_id: int, change: Callable[[set[str]], set[str]]) -> None:
        """Replace the selection with change(selection), safe against quick double taps."""
        async with self.pool.acquire() as con, con.transaction():
            await con.execute("SELECT 1 FROM users WHERE id = $1 FOR UPDATE", user_id)
            old = {r["topic"] for r in await con.fetch("SELECT topic FROM user_topics WHERE user_id = $1", user_id)}
            new = change(old)
            await con.execute(
                "DELETE FROM user_topics WHERE user_id = $1 AND topic = ANY($2)", user_id, list(old - new)
            )
            await con.execute("INSERT INTO user_topics SELECT $1, unnest($2::text[])", user_id, list(new - old))

    # ---- who the users are, and inviting them to the channel (invite.py) ----

    async def set_name(self, user_id: int, name: str, username: str | None) -> None:
        """Only for a known user: a stranger is not stored just for being seen."""
        await self.pool.execute(
            """UPDATE users SET name = $2, username = $3
               WHERE id = $1 AND (name, username) IS DISTINCT FROM ($2, $3)""", user_id, name[:200], username
        )

    # ---- questions answered by typing ----

    async def wait_for(self, user_id: int, what: str | None) -> None:
        await self.pool.execute(
            "UPDATE users SET waiting = $2 WHERE id = $1 AND waiting IS DISTINCT FROM $2", user_id, what)

    async def waiting(self, user_id: int) -> str | None:
        return await self.pool.fetchval("SELECT waiting FROM users WHERE id = $1", user_id)

    # ---- CV ----

    async def cv(self, user_id: int) -> dict | None:
        """The answers of an order that is not placed yet: {step, data}."""
        row = await self.pool.fetchrow("SELECT step, data FROM cvs WHERE user_id = $1", user_id)
        return {"step": row["step"], "data": json.loads(row["data"])} if row else None

    async def save_cv(self, user_id: int, step: str, data: dict) -> None:
        await self.pool.execute(
            """INSERT INTO cvs (user_id, step, data) VALUES ($1, $2, $3)
               ON CONFLICT (user_id) DO UPDATE SET step = $2, data = $3, updated_at = now()""",
            user_id, step, json.dumps(data, ensure_ascii=False))

    async def delete_cv(self, user_id: int) -> None:
        await self.pool.execute("DELETE FROM cvs WHERE user_id = $1", user_id)

    async def order_cv(self, user_id: int, prices: dict[str, int]) -> int | None:
        """Turn the answers into a paid order. None when the balance is short or the answers are gone."""
        async with self.pool.acquire() as con, con.transaction():
            await con.execute("SELECT 1 FROM users WHERE id = $1 FOR UPDATE", user_id)  # one purchase at a time
            data = await con.fetchval("SELECT data FROM cvs WHERE user_id = $1", user_id)
            if data is None:
                return None
            price = prices[json.loads(data)["lang"]]
            if await con.fetchval("SELECT COALESCE(sum(amount), 0) FROM ledger WHERE user_id = $1", user_id) < price:
                return None
            order = await con.fetchval(
                "INSERT INTO cv_orders (user_id, price, data) VALUES ($1, $2, $3) RETURNING id", user_id, price, data)
            await con.execute("INSERT INTO ledger (user_id, amount, kind, ref) VALUES ($1, $2, 'cv', $3)",
                              user_id, -price, f"cv:{order}")
            await con.execute("DELETE FROM cvs WHERE user_id = $1", user_id)
            return order

    async def cv_order(self, order_id: int) -> dict | None:
        row = await self.pool.fetchrow(
            """SELECT o.*, u.name, u.username, to_char(o.created_at AT TIME ZONE 'Africa/Cairo', 'DD/MM HH24:MI') AS day
               FROM cv_orders o LEFT JOIN users u ON u.id = o.user_id WHERE o.id = $1""", order_id)
        return {**row, "data": json.loads(row["data"]), "result": json.loads(row["result"]),
                "files": json.loads(row["files"])} if row else None

    async def cv_orders(self, user_id: int | None = None, limit: int = 20) -> list[asyncpg.Record]:
        """The user's own, newest first, or everyone's open ones, oldest first."""
        return await self.pool.fetch(
            f"""SELECT id, status, price, data->>'lang' AS lang, data->>'name' AS name,
                       to_char(created_at AT TIME ZONE 'Africa/Cairo', 'DD/MM') AS day
                FROM cv_orders WHERE {"user_id = $1 ORDER BY id DESC" if user_id else "$1::bigint IS NULL AND status IN ('new', 'working') ORDER BY id"}
                LIMIT $2""", user_id, limit)

    async def move_order(self, order_id: int, old: tuple[str, ...], new: str) -> bool:
        """Change the status once: False when the order is not in one of the old ones."""
        return bool(await self.pool.fetchval(
            """UPDATE cv_orders SET status = $3, done_at = CASE WHEN $3 = 'done' THEN now() END
               WHERE id = $1 AND status = ANY($2) RETURNING true""", order_id, list(old), new))

    async def order_file(self, order_id: int, file: dict | None) -> int:
        """Add a finished file to an open order, or start over with None. Returns how many there are."""
        return await self.pool.fetchval(
            """UPDATE cv_orders SET result = CASE WHEN $2::jsonb IS NULL THEN '[]' ELSE result || $2::jsonb END
               WHERE id = $1 AND status IN ('new', 'working') RETURNING jsonb_array_length(result)""",
            order_id, None if file is None else json.dumps([file])) or 0

    async def keep_files(self, order_id: int) -> None:
        """What was delivered stays with the order, also while a change to it is written."""
        await self.pool.execute("UPDATE cv_orders SET files = result WHERE id = $1", order_id)

    async def cancel_order(self, order_id: int) -> asyncpg.Record | None:
        """Cancel an open order and give its price back to the balance. None when it is not open."""
        async with self.pool.acquire() as con, con.transaction():
            row = await con.fetchrow(
                """UPDATE cv_orders SET status = 'cancelled' WHERE id = $1 AND status IN ('new', 'working')
                   RETURNING user_id, price""", order_id)
            if row is None or not await con.fetchval(  # reopened for a change: the price goes back once at most
                    """INSERT INTO ledger (user_id, amount, kind, ref) VALUES ($1, $2, 'back', $3)
                       ON CONFLICT (ref) DO NOTHING RETURNING true""", row["user_id"], row["price"], f"back:{order_id}"):
                return None
            return row

    async def forget_orders(self) -> None:
        """Finished orders of deleted accounts keep no personal data."""
        await self.pool.execute(
            """UPDATE cv_orders o SET data = jsonb_build_object('lang', data->'lang'), result = '[]', files = '[]'
               WHERE status IN ('done', 'cancelled') AND data ? 'name' AND NOT EXISTS (SELECT 1 FROM users WHERE id = o.user_id)""")

    # ---- applying for the user (apply.py) ----

    async def can_apply(self, user_id: int) -> bool:
        """The feature is open for everyone, or this account tests it."""
        return bool(await self.pool.fetchval(
            """SELECT EXISTS (SELECT 1 FROM options WHERE name = 'apply_open' AND value = 1)
                   OR EXISTS (SELECT 1 FROM users WHERE id = $1 AND apply_trial)""", user_id))

    async def new_trial_code(self) -> int:
        """For one account only. A new code replaces the last one."""
        code = secrets.randbelow(900_000_000) + 100_000_000
        await self.set_option("apply_trial_code", code)
        return code

    async def use_trial(self, user_id: int, code: int) -> bool:
        await self._add(self.pool, user_id)
        async with self.pool.acquire() as con, con.transaction():
            if not await con.fetchval("DELETE FROM options WHERE name = 'apply_trial_code' AND value = $1 RETURNING true", code):
                return False
            await con.execute("UPDATE users SET apply_trial = true WHERE id = $1", user_id)
            return True

    async def testers(self) -> list[asyncpg.Record]:
        return await self.pool.fetch("SELECT id, name, username FROM users WHERE apply_trial ORDER BY id LIMIT 20")

    async def clear_testers(self) -> None:
        await self.pool.execute("UPDATE users SET apply_trial = false WHERE apply_trial")

    async def apply_profile(self, user_id: int) -> dict | None:
        data = await self.pool.fetchval("SELECT data FROM apply_profiles WHERE user_id = $1", user_id)
        return json.loads(data) if data else None

    async def save_apply_profile(self, user_id: int, data: dict) -> None:
        await self.pool.execute(
            """INSERT INTO apply_profiles (user_id, data) VALUES ($1, $2)
               ON CONFLICT (user_id) DO UPDATE SET data = $2, updated_at = now()""", user_id, json.dumps(data, ensure_ascii=False))

    async def wipe_apply_profile(self, user_id: int) -> None:
        """Requests a company already has stay until they end; the others go, and closed ones keep no details."""
        async with self.pool.acquire() as con, con.transaction():
            await con.execute("DELETE FROM apply_profiles WHERE user_id = $1", user_id)
            await con.execute("DELETE FROM apply_requests WHERE user_id = $1 AND status = 'draft'", user_id)
            await con.execute("UPDATE apply_requests SET status = 'cancelled' WHERE user_id = $1 AND status = 'new'", user_id)
            await con.execute("UPDATE apply_requests SET data = '{}' WHERE user_id = $1 AND status NOT IN ('sent', 'meeting')", user_id)

    async def finished_cv(self, user_id: int) -> dict | None:
        """The last CV delivered to the user, when its files can be sent on."""
        row = await self.pool.fetchrow(
            """SELECT data, files FROM cv_orders WHERE user_id = $1 AND status = 'done' AND files->0 ? 'kind'
               ORDER BY id DESC LIMIT 1""", user_id)
        return {"data": json.loads(row["data"]), "files": json.loads(row["files"])} if row else None

    async def jobs_to_apply(self, user_id: int) -> list[asyncpg.Record]:
        """Recent jobs the user got, or the newest ones for who gets none (an admin who tests)."""
        return await self.pool.fetch(
            """SELECT j.id, j.body, j.contacts FROM jobs j
               WHERE j.status = 'published' AND j.published_at > now() - interval '7 days'
                 AND NOT EXISTS (SELECT 1 FROM apply_requests WHERE user_id = $1 AND job_id = j.id AND status <> 'draft')
                 AND (EXISTS (SELECT 1 FROM deliveries WHERE user_id = $1 AND job_id = j.id AND status = 'sent')
                      OR NOT EXISTS (SELECT 1 FROM user_topics WHERE user_id = $1))
               ORDER BY j.published_at DESC, j.id DESC LIMIT 60""", user_id)

    async def draft_request(self, user_id: int, job_id: int, target: str, message: str) -> int:
        """The user's request for this job: a new draft, or the one there is. A cancelled one starts again."""
        return await self.pool.fetchval(
            """INSERT INTO apply_requests AS r (user_id, job_id, target, message) VALUES ($1, $2, $3, $4)
               ON CONFLICT (user_id, job_id) DO UPDATE SET
                   target = CASE WHEN r.status = 'cancelled' THEN $3 ELSE r.target END,
                   message = CASE WHEN r.status = 'cancelled' THEN $4 ELSE r.message END,
                   status = CASE WHEN r.status = 'cancelled' THEN 'draft' ELSE r.status END
               RETURNING id""", user_id, job_id, target, message)

    async def set_request_text(self, request_id: int, message: str) -> None:
        await self.pool.execute("UPDATE apply_requests SET message = $2 WHERE id = $1 AND status = 'draft'", request_id, message)

    async def place_request(self, request_id: int, data: dict, limit: int) -> str:
        """Hand a draft to the team: "ok", "limit" for too many today, "gone" when the job or the draft is."""
        async with self.pool.acquire() as con, con.transaction():
            user_id = await con.fetchval(
                """SELECT r.user_id FROM apply_requests r JOIN jobs j ON j.id = r.job_id
                   WHERE r.id = $1 AND r.status = 'draft' AND j.status = 'published'""", request_id)
            if user_id is None:
                return "gone"
            await con.execute("SELECT 1 FROM users WHERE id = $1 FOR UPDATE", user_id)
            if await con.fetchval("SELECT count(*) FROM apply_requests WHERE user_id = $1 AND asked_at > now() - interval '1 day'", user_id) >= limit:
                return "limit"
            return "ok" if await con.fetchval(
                "UPDATE apply_requests SET status = 'new', data = $2, asked_at = now() WHERE id = $1 AND status = 'draft' RETURNING true",
                request_id, json.dumps(data, ensure_ascii=False)) else "gone"

    async def apply_request(self, request_id: int) -> dict | None:
        row = await self.pool.fetchrow(
            """SELECT r.*, j.body, u.name, u.username, to_char(COALESCE(r.asked_at, r.created_at) AT TIME ZONE 'Africa/Cairo', 'DD/MM') AS day,
                      (SELECT count(*) FROM apply_requests o WHERE o.target = r.target AND o.user_id <> r.user_id
                          AND o.status NOT IN ('draft', 'cancelled', 'unfit') AND o.asked_at > now() - interval '30 days') AS others
               FROM apply_requests r JOIN jobs j ON j.id = r.job_id JOIN users u ON u.id = r.user_id WHERE r.id = $1""", request_id)
        return {**row, "data": json.loads(row["data"])} if row else None

    async def apply_requests(self, user_id: int, limit: int = 10) -> list[asyncpg.Record]:
        return await self.pool.fetch(
            """SELECT r.id, r.status, j.body FROM apply_requests r JOIN jobs j ON j.id = r.job_id
               WHERE r.user_id = $1 AND r.status <> 'draft' ORDER BY r.asked_at DESC LIMIT $2""", user_id, limit)

    async def open_requests(self, limit: int = 25) -> list[asyncpg.Record]:
        """What the team works on, the ones not sent yet first."""
        return await self.pool.fetch(
            """SELECT r.id, r.status, r.data->>'name' AS name, j.body FROM apply_requests r JOIN jobs j ON j.id = r.job_id
               WHERE r.status IN ('new', 'sent', 'meeting') ORDER BY r.status <> 'new', r.id LIMIT $1""", limit)

    async def move_request(self, request_id: int, old: tuple[str, ...], new: str) -> bool:
        """Change the status once. A request that ended keeps no copy of the user's details."""
        return bool(await self.pool.fetchval(
            """UPDATE apply_requests SET status = $3, data = CASE WHEN $3 IN ('sent', 'meeting') THEN data ELSE '{}' END
               WHERE id = $1 AND status = ANY($2) RETURNING true""", request_id, list(old), new))

    async def set_meeting(self, request_id: int, text: str) -> None:
        await self.pool.execute(
            """UPDATE apply_requests SET status = 'meeting', meeting = $2, coming = NULL
               WHERE id = $1 AND status IN ('sent', 'meeting')""", request_id, text)

    async def set_coming(self, request_id: int, coming: bool) -> bool:
        """False when that was the answer already."""
        return bool(await self.pool.fetchval(
            """UPDATE apply_requests SET coming = $2 WHERE id = $1 AND status = 'meeting' AND coming IS DISTINCT FROM $2
               RETURNING true""", request_id, coming))

    async def mark_applied(self, user_id: int, job_id: int) -> None:
        await self.pool.execute("INSERT INTO applications (user_id, job_id) VALUES ($1, $2) ON CONFLICT DO NOTHING", user_id, job_id)

    # ---- wallet ----

    async def balance(self, user_id: int) -> int:
        return await self.pool.fetchval("SELECT COALESCE(sum(amount), 0) FROM ledger WHERE user_id = $1", user_id)

    async def entries(self, user_id: int, limit: int, page: int = 0) -> list[asyncpg.Record]:
        """One more than limit, to know whether there is another page."""
        return await self.pool.fetch(
            """SELECT amount, kind, to_char(at AT TIME ZONE 'Africa/Cairo', 'DD/MM/YYYY') AS day
               FROM ledger WHERE user_id = $1 ORDER BY id DESC LIMIT $2 OFFSET $3""", user_id, limit + 1, page * limit)

    async def pay_to(self) -> dict[str, str]:
        return {r["method"]: r["account"] for r in await self.pool.fetch("SELECT * FROM pay_to")}

    async def set_pay_to(self, method: str, account: str | None) -> None:
        await self.pool.execute("DELETE FROM pay_to WHERE method = $1", method)
        if account:
            await self.pool.execute("INSERT INTO pay_to VALUES ($1, $2)", method, account)

    async def seed_pay_to(self, accounts: dict[str, str]) -> None:
        """Once in the life of a database, and never over what the admin entered."""
        async with self.pool.acquire() as con, con.transaction():
            if await con.fetchval("INSERT INTO options VALUES ('pay_seeded', 1) ON CONFLICT DO NOTHING RETURNING true"):
                await con.executemany("INSERT INTO pay_to VALUES ($1, $2) ON CONFLICT DO NOTHING", list(accounts.items()))

    async def open_topup(self, user_id: int, method: str, amount: int, for_cv: bool = False) -> int | None:
        """Start a request in place of an unfinished one. None while another waits for the admin."""
        async with self.pool.acquire() as con, con.transaction():
            await con.execute("SELECT 1 FROM users WHERE id = $1 FOR UPDATE", user_id)
            await con.execute("UPDATE topups SET status = 'cancelled' WHERE user_id = $1 AND status = 'open'", user_id)
            return await con.fetchval(
                "INSERT INTO topups (user_id, method, amount, for_cv) VALUES ($1, $2, $3, $4) ON CONFLICT DO NOTHING RETURNING id",
                user_id, method, amount, for_cv)

    async def send_topup(self, topup_id: int, sender: str | None, photo: str | None = None, photo_uid: str | None = None) -> bool:
        """The sender or a picture is enough: the request waits for the admin now."""
        return bool(await self.pool.fetchval(
            """UPDATE topups SET sender = $2, photo = $3, photo_uid = $4, status = 'pending'
               WHERE id = $1 AND status = 'open' RETURNING true""", topup_id, sender, photo, photo_uid))

    async def topup(self, topup_id: int) -> asyncpg.Record | None:
        return await self.pool.fetchrow(
            """SELECT t.*, u.name, u.username,
                      to_char(t.created_at AT TIME ZONE 'Africa/Cairo', 'DD/MM HH24:MI') AS day,
                      (SELECT count(*) FROM topups o WHERE o.photo_uid = t.photo_uid AND o.id <> t.id) AS same_photo,
                      (SELECT count(*) FROM topups o WHERE o.user_id = t.user_id AND o.status = 'approved') AS approved
               FROM topups t LEFT JOIN users u ON u.id = t.user_id WHERE t.id = $1""", topup_id)

    async def next_topup(self) -> asyncpg.Record | None:
        found = await self.pool.fetchval("SELECT min(id) FROM topups WHERE status = 'pending'")
        return await self.topup(found) if found else None

    async def decide_topup(self, topup_id: int, admin_id: int, amount: int) -> asyncpg.Record | None:
        """amount 0 rejects. None when it was decided already."""
        async with self.pool.acquire() as con, con.transaction():
            row = await con.fetchrow(
                """UPDATE topups SET status = $2, decided_by = $3, decided_at = now()
                   WHERE id = $1 AND status = 'pending' RETURNING user_id, amount, for_cv""",
                topup_id, "approved" if amount else "rejected", admin_id)
            if row and amount:
                await con.execute("INSERT INTO ledger (user_id, amount, kind, ref) VALUES ($1, $2, 'cash', $3)",
                                  row["user_id"], amount, f"topup:{topup_id}")
            return row

    async def add_stars(self, user_id: int, amount: int, stars: int, charge: str) -> int | None:
        """The entry of a payment by Telegram Stars. None when it was counted already."""
        return await self.pool.fetchval(
            """INSERT INTO ledger (user_id, amount, kind, ref, stars) VALUES ($1, $2, 'stars', $3, $4)
               ON CONFLICT (ref) DO NOTHING RETURNING id""", user_id, amount, f"stars:{charge}", stars)

    async def take_back_stars(self, entry_id: int) -> asyncpg.Record | None:
        """Take a Stars payment off the balance before it is returned. None when it was spent or returned already."""
        async with self.pool.acquire() as con, con.transaction():
            row = await con.fetchrow(
                "SELECT user_id, amount, stars, substr(ref, 7) AS charge FROM ledger WHERE id = $1 AND kind = 'stars'", entry_id)
            if row is None:
                return None
            await con.execute("SELECT 1 FROM users WHERE id = $1 FOR UPDATE", row["user_id"])
            if await con.fetchval("SELECT COALESCE(sum(amount), 0) FROM ledger WHERE user_id = $1", row["user_id"]) < row["amount"]:
                return None
            done = await con.fetchval(
                """INSERT INTO ledger (user_id, amount, kind, ref) VALUES ($1, $2, 'refund', $3)
                   ON CONFLICT (ref) DO NOTHING RETURNING true""", row["user_id"], -row["amount"], f"refund:{entry_id}")
            return row if done else None

    async def undo_refund(self, entry_id: int) -> None:
        """Telegram did not return the Stars, so the balance is whole again."""
        await self.pool.execute("DELETE FROM ledger WHERE ref = $1", f"refund:{entry_id}")

    async def money(self) -> asyncpg.Record:
        return await self.pool.fetchrow(
            """SELECT COALESCE(sum(amount) FILTER (WHERE kind = 'cash'), 0) AS cash,
                      COALESCE(sum(stars) FILTER (WHERE kind = 'stars'), 0) AS stars,
                      (SELECT count(*) FROM cv_orders WHERE status <> 'cancelled') AS cvs,
                      (SELECT count(*) FROM cv_orders WHERE status <> 'cancelled' AND created_at > now() - interval '1 day') AS today,
                      COALESCE(sum(amount), 0) AS owed,
                      (SELECT count(*) FROM topups WHERE status = 'pending') AS pending,
                      (SELECT count(*) FROM cvs) AS started
               FROM ledger""")

    async def option(self, name: str, default: int) -> int:
        value = await self.pool.fetchval("SELECT value FROM options WHERE name = $1", name)
        return default if value is None else value

    async def set_option(self, name: str, value: int) -> None:
        await self.pool.execute(
            "INSERT INTO options VALUES ($1, $2) ON CONFLICT (name) DO UPDATE SET value = $2", name, value
        )

    async def to_check(self, limit: int = 50) -> list[asyncpg.Record]:
        """Users whose membership of the channel is old news, and those due for a card (due)."""
        per_day = await self.option("invites", INVITES_PER_DAY)
        first, last = INVITE_HOURS
        return await self.pool.fetch(
            f"""SELECT * FROM (
                    SELECT id, invite_count, invite_message, checked_at,
                           $1 > 0 AND in_channel IS NOT TRUE AND {SETTLED}
                           AND extract(hour FROM now() AT TIME ZONE 'Africa/Cairo') >= {first}
                           AND extract(hour FROM now() AT TIME ZONE 'Africa/Cairo') < {last}
                           AND (invited_at IS NULL
                                OR invited_at <= now() - interval '{last - first} hours' / greatest($1, 1)) AS due
                    FROM users u WHERE state = 'active') u
                WHERE checked_at IS NULL OR checked_at < now() - interval '12 hours'
                   OR due AND checked_at < now() - interval '10 minutes'
                ORDER BY checked_at NULLS FIRST, id LIMIT $2""", per_day, limit
        )

    async def set_membership(self, user_id: int, inside: bool) -> None:
        await self.pool.execute("UPDATE users SET in_channel = $2, checked_at = now() WHERE id = $1", user_id, inside)

    async def touch_check(self, user_id: int) -> None:
        await self.pool.execute("UPDATE users SET checked_at = now() WHERE id = $1", user_id)

    async def claim_invite(self, user_id: int) -> None:
        await self.pool.execute(
            "UPDATE users SET invited_at = now(), invite_count = invite_count + 1 WHERE id = $1", user_id
        )

    async def set_invite_message(self, user_id: int, message_id: int | None) -> None:
        await self.pool.execute("UPDATE users SET invite_message = $2 WHERE id = $1", user_id, message_id)

    async def jobs_today(self) -> int:
        return await self.pool.fetchval(
            "SELECT count(*) FROM jobs WHERE status = 'published' AND posted_at > now() - interval '1 day'"
        )

    async def invite_stats(self) -> asyncpg.Record:
        return await self.pool.fetchrow(
            """SELECT count(*) FILTER (WHERE in_channel) AS inside,
                      count(*) FILTER (WHERE NOT in_channel) AS outside,
                      count(*) FILTER (WHERE in_channel IS NULL) AS unknown,
                      count(*) FILTER (WHERE invite_count > 0) AS invited,
                      count(*) FILTER (WHERE invite_count > 0 AND in_channel) AS won
               FROM users WHERE state = 'active'"""
        )

    async def people(self, which: str, page: int, size: int, text: str = "") -> tuple[int, list[asyncpg.Record]]:
        """One page of subscribers for the admin, newest first, and how many there are in all."""
        where = PEOPLE[which]
        args = []
        if text:
            where = "(strpos(lower(name), lower($1)) > 0 OR strpos(lower(username), lower($1)) > 0 OR id::text = $1)"
            args = [text]
        where += " AND state <> 'admin'"
        total = await self.pool.fetchval(f"SELECT count(*) FROM users WHERE {where}", *args)
        rows = await self.pool.fetch(
            f"""SELECT id, name, username, state, in_channel, places, setup, source,
                       to_char(created_at AT TIME ZONE 'Africa/Cairo', 'FMDD/FMMM/YYYY') AS day,
                       ARRAY(SELECT topic FROM user_topics WHERE user_id = users.id ORDER BY topic) AS topics
                FROM users WHERE {where} ORDER BY created_at DESC, id DESC LIMIT {size} OFFSET {page * size}""", *args
        )
        return total, rows

    async def apply_merges(self, taxonomy: Taxonomy) -> int:
        """Move stored choices and job topics off specialties that merged.yaml retired."""
        old = list(taxonomy.merged)
        users = await self.pool.fetch("SELECT DISTINCT user_id FROM user_topics WHERE topic = ANY($1)", old)
        for r in users:
            await self.change_topics(r["user_id"], taxonomy.modernize)
        async with self.pool.acquire() as con, con.transaction():
            await con.execute(
                """INSERT INTO job_topics SELECT jt.job_id, m.new FROM job_topics jt
                   JOIN unnest($1::text[], $2::text[]) AS m(old, new) ON m.old = jt.topic
                   ON CONFLICT DO NOTHING""", old, list(taxonomy.merged.values())
            )
            await con.execute("DELETE FROM job_topics WHERE topic = ANY($1)", old)
        return len(users)

    # ---- jobs ----

    async def add_job(self, job: NewJob, duplicate_days: int, queue: bool = True) -> tuple[int | None, str]:
        """Store a job and queue it for its users in one transaction.

        queue=False is for old posts: they feed /latest and duplicate checks only.

        Returns (id, status); (None, 'seen') when this very message was stored before.
        """
        async with self.pool.acquire() as con, con.transaction():
            # Serialises ingestion so two copies arriving together cannot both pass the check.
            await con.execute("SELECT pg_advisory_xact_lock($1)", INGEST_LOCK)
            duplicate = await con.fetchval(
                """SELECT 1 FROM jobs WHERE fingerprint = $1 AND status <> 'duplicate'
                   AND posted_at > now() - make_interval(days => $2) LIMIT 1""",
                job.fingerprint, duplicate_days,
            )
            if duplicate:
                status = "duplicate"
            elif job.review_reason:
                status = "review" if queue else "archived"
            else:
                status = "published"
            job_id = await con.fetchval(
                """INSERT INTO jobs (source_chat_id, source_message_id, source_url, body, contacts, fingerprint,
                                     status, review_reason, posted_at, places, traits, min_years, ad_age, restyle, published_at)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, CASE WHEN $7 = 'published' THEN $9::timestamptz END)
                   ON CONFLICT (source_chat_id, source_message_id) DO NOTHING RETURNING id""",
                job.chat_id, job.message_id, job.url, job.body, job.contacts, job.fingerprint,
                status, job.review_reason, job.posted_at, job.places, job.traits, job.min_years,
                job.ad_age, "waiting" if job.restyle else None,
            )
            if job_id is None:
                return None, "seen"
            await self._set_topics(con, job_id, job.topics)
            if status == "published":
                await self._number(con, job_id)
                if queue:
                    await self._queue_job(con, job_id)
            return job_id, status

    @staticmethod
    async def _set_topics(con, job_id: int, topics) -> None:
        await con.execute("DELETE FROM job_topics WHERE job_id = $1", job_id)
        await con.execute("INSERT INTO job_topics SELECT $1, unnest($2::text[])", job_id, sorted(topics))

    @staticmethod
    async def _number(con, job_id: int) -> None:
        """Give a published job the next number of each of its domains. It keeps the ones it has."""
        await con.execute(
            """WITH new AS (
                   SELECT split_part(topic, '.', 1) AS domain FROM job_topics WHERE job_id = $1
                   EXCEPT SELECT domain FROM job_numbers WHERE job_id = $1
               ), next AS (
                   INSERT INTO domain_counters SELECT domain, 1 FROM new ORDER BY domain
                   ON CONFLICT (domain) DO UPDATE SET last = domain_counters.last + 1 RETURNING domain, last
               )
               INSERT INTO job_numbers SELECT $1, domain, last FROM next""", job_id
        )

    @staticmethod
    async def _queue_job(con, job_id: int) -> int:
        result = await con.execute(
            f"""INSERT INTO deliveries (user_id, job_id)
               SELECT u.id, $1 FROM users u JOIN jobs j ON j.id = $1
               WHERE u.state = 'active' AND {SETTLED} AND {PLACE} AND {WORK} AND EXISTS (
                   SELECT 1 FROM user_topics ut JOIN job_topics jt ON jt.job_id = $1 AND {MATCH}
                   WHERE ut.user_id = u.id)
               ON CONFLICT DO NOTHING""",
            job_id,
        )
        return int(result.split()[-1])

    async def queue_latest(self, user_id: int, ttl_days: int, limit: int = 5) -> int:
        """Queue the newest matching jobs the user has not received yet."""
        result = await self.pool.execute(
            f"""INSERT INTO deliveries (user_id, job_id, asked) SELECT $1, j.id, true {UNSEEN}
                ORDER BY j.published_at DESC LIMIT $3
                ON CONFLICT (user_id, job_id) DO UPDATE SET status = 'pending', next_attempt_at = now(), asked = true
                WHERE deliveries.status IN ('cancelled', 'pending')""",
            user_id, ttl_days, limit,
        )
        return int(result.split()[-1])

    async def count_latest(self, user_id: int, ttl_days: int) -> int:
        return await self.pool.fetchval(f"SELECT count(*) {UNSEEN}", user_id, ttl_days)

    async def received(self, user_id: int) -> int:
        """Jobs delivered to the user in the last 7 days."""
        return await self.pool.fetchval(
            """SELECT count(*) FROM deliveries WHERE user_id = $1 AND status = 'sent'
               AND sent_at > now() - interval '7 days'""", user_id
        )

    async def set_places(self, user_id: int, key: str | None) -> None:
        """Toggle one governorate; None means everywhere."""
        await self.pool.execute(
            """UPDATE users SET places = CASE WHEN $2::text IS NULL THEN '{}'
                   WHEN $2 = ANY(places) THEN array_remove(places, $2) ELSE places || $2 END
               WHERE id = $1""", user_id, key
        )

    async def toggle_work(self, user_id: int, key: str) -> None:
        """key: strict, or a working time."""
        if key == "strict":
            await self.pool.execute("UPDATE users SET work_strict = NOT work_strict WHERE id = $1", user_id)
        else:
            await self.pool.execute(
                """UPDATE users SET work = CASE WHEN $2 = ANY(work) THEN array_remove(work, $2) ELSE work || $2 END
                   WHERE id = $1""", user_id, key
            )

    async def work_effect(self, user_id: int) -> tuple[int, int]:
        """(jobs of the last 7 days that pass the experience and work filters, all that suit the topics and places)."""
        row = await self.pool.fetchrow(
            f"""SELECT count(*) FILTER (WHERE {WORK}) AS passing, count(*) AS total
                FROM jobs j JOIN users u ON u.id = $1
                WHERE j.status = 'published' AND j.published_at > now() - interval '7 days' AND {PLACE}
                  AND EXISTS (SELECT 1 FROM job_topics jt JOIN user_topics ut ON ut.user_id = $1 AND {MATCH}
                              WHERE jt.job_id = j.id)""", user_id
        )
        return row["passing"], row["total"]

    async def toggle_experience(self, user_id: int, years: int | None) -> None:
        """years: one of traits.EXPERIENCE, or None to clear the choice."""
        await self.pool.execute(
            """UPDATE users SET experience = CASE WHEN $2::smallint IS NULL THEN '{}'
                   WHEN $2 = ANY(experience) THEN array_remove(experience, $2) ELSE experience || $2 END
               WHERE id = $1""", user_id, years)

    async def set_setup(self, user_id: int, state: int | None) -> None:
        await self.pool.execute("UPDATE users SET setup = $2 WHERE id = $1", user_id, state)

    async def toggle_quiet(self, user_id: int) -> None:
        await self.pool.execute("UPDATE users SET quiet = NOT quiet WHERE id = $1", user_id)

    # ---- what users do with a job ----

    async def today_counts(self, user_id: int) -> dict[str, int]:
        """{domain of the user's choices: jobs of today}, without the domains that have none."""
        return {r["domain"]: r["jobs"] for r in await self.pool.fetch(
            f"SELECT split_part(ut.topic, '.', 1) AS domain, count(DISTINCT j.id) AS jobs {TODAY} GROUP BY 1", user_id)}

    async def today_jobs(self, user_id: int, domain: str) -> list[asyncpg.Record]:
        return await self.pool.fetch(
            f"SELECT DISTINCT j.id, j.body, j.posted_at {TODAY} AND split_part(ut.topic, '.', 1) = $2"
            " ORDER BY j.posted_at DESC, j.id DESC", user_id, domain
        )

    async def queue_today(self, user_id: int, domain: str) -> int:
        """Queue every job of today's summary, in its order, received before or not. Returns how many were added."""
        result = await self.pool.execute(
            f"""INSERT INTO deliveries (user_id, job_id, asked, next_attempt_at)
                SELECT $1, id, true, now() + row_number() OVER (ORDER BY posted_at DESC, id DESC) * interval '1 microsecond'
                FROM (SELECT DISTINCT j.id, j.posted_at {TODAY} AND split_part(ut.topic, '.', 1) = $2) today
                ON CONFLICT (user_id, job_id) DO UPDATE
                SET status = 'pending', asked = true, attempts = 0, next_attempt_at = excluded.next_attempt_at
                WHERE deliveries.status <> 'sending' AND NOT (deliveries.status = 'pending' AND deliveries.asked)""",
            user_id, domain,
        )
        return int(result.split()[-1])

    async def ask_for_cv(self, user_id: int) -> None:
        await self.pool.execute(
            "UPDATE users SET cv_notify_at = COALESCE(cv_notify_at, now()) WHERE id = $1", user_id)

    async def cv_asked(self) -> tuple[int, int]:
        """How many want to hear of the CV feature, and how many of them asked in the last day."""
        return tuple(await self.pool.fetchrow(
            """SELECT count(cv_notify_at), count(*) FILTER (WHERE cv_notify_at > now() - interval '1 day')
               FROM users WHERE state <> 'admin'"""))

    async def received_job(self, user_id: int, job_id: int) -> asyncpg.Record | None:
        """A job this user received, with what they did with it."""
        return await self.pool.fetchrow(
            f"""SELECT {CARD.format(user="$1")}, j.status,
                      EXISTS (SELECT 1 FROM saved WHERE user_id = $1 AND job_id = j.id) AS saved,
                      EXISTS (SELECT 1 FROM applications WHERE user_id = $1 AND job_id = j.id) AS applied
               FROM jobs j JOIN deliveries d ON d.job_id = j.id AND d.user_id = $1 WHERE j.id = $2""",
            user_id, job_id,
        )

    async def public_job(self, job_id: int, user_id: int) -> asyncpg.Record | None:
        """A published job opened from a shared link, by anyone."""
        return await self.pool.fetchrow(
            f"""SELECT {CARD.format(user="$2")},
                      (extract(epoch FROM now() - j.published_at) / 86400)::int AS days
               FROM jobs j WHERE j.id = $1 AND j.status = 'published'""", job_id, user_id
        )

    async def mark_opened(self, user_id: int, job_id: int) -> None:
        """The user has this job now: its buttons work, and the queue does not send it again."""
        await self.pool.execute(
            """INSERT INTO deliveries (user_id, job_id, status, sent_at) VALUES ($1, $2, 'sent', now())
               ON CONFLICT (user_id, job_id) DO UPDATE SET status = 'sent', sent_at = now()
               WHERE deliveries.status NOT IN ('sent', 'sending')""", user_id, job_id
        )

    async def toggle_saved(self, user_id: int, job_id: int) -> None:
        await self._toggle("saved", user_id, job_id)

    async def toggle_applied(self, user_id: int, job_id: int) -> None:
        await self._toggle("applications", user_id, job_id)

    async def _toggle(self, table: str, user_id: int, job_id: int) -> None:
        async with self.pool.acquire() as con, con.transaction():
            if not await con.fetchval(
                f"DELETE FROM {table} WHERE user_id = $1 AND job_id = $2 RETURNING true", user_id, job_id
            ):
                await con.execute(f"INSERT INTO {table} VALUES ($1, $2) ON CONFLICT DO NOTHING", user_id, job_id)

    async def applied(self, user_id: int) -> list[asyncpg.Record]:
        """The user's own record, so it keeps ads that were stopped later."""
        return await self.pool.fetch(
            """SELECT j.id, j.body, to_char(a.applied_at AT TIME ZONE 'Africa/Cairo', 'FMDD/FMMM') AS day
               FROM applications a JOIN jobs j ON j.id = a.job_id
               WHERE a.user_id = $1 ORDER BY a.applied_at DESC, j.id DESC""", user_id
        )

    async def saved(self, user_id: int) -> list[asyncpg.Record]:
        return await self.pool.fetch(
            """SELECT j.id, j.body FROM saved s JOIN jobs j ON j.id = s.job_id
               WHERE s.user_id = $1 AND j.status = 'published' ORDER BY s.saved_at DESC""", user_id
        )

    async def report(self, user_id: int, job_id: int, reason: str, limit: int) -> bool:
        """Record a report. True when it is the one that puts the ad on hold.

        A held ad goes back to review, and the queue skips it until an admin decides.
        """
        async with self.pool.acquire() as con, con.transaction():
            await con.execute("SELECT 1 FROM jobs WHERE id = $1 FOR UPDATE", job_id)
            await con.execute(
                """INSERT INTO reports (user_id, job_id, reason) VALUES ($1, $2, $3)
                   ON CONFLICT (user_id, job_id) DO UPDATE SET reason = $3""", user_id, job_id, reason
            )
            return bool(await con.fetchval(
                """UPDATE jobs SET status = 'review', review_reason = 'reports'
                   WHERE id = $1 AND status = 'published' AND NOT cleared
                     AND (SELECT count(*) FROM reports WHERE job_id = $1 AND reason <> 'topic') >= $2
                   RETURNING true""", job_id, limit
            ))

    async def reports(self, job_id: int) -> dict[str, int]:
        return {r["reason"]: r["n"] for r in await self.pool.fetch(
            "SELECT reason, count(*) AS n FROM reports WHERE job_id = $1 GROUP BY reason", job_id
        )}

    async def cursor(self, chat_id: int) -> int | None:
        return await self.pool.fetchval("SELECT last_id FROM web_cursor WHERE chat_id = $1", chat_id)

    async def set_cursor(self, chat_id: int, last_id: int) -> None:
        await self.pool.execute(
            """INSERT INTO web_cursor (chat_id, last_id) VALUES ($1, $2)
               ON CONFLICT (chat_id) DO UPDATE SET last_id = $2, read_at = now()""", chat_id, last_id
        )

    async def next_restyle(self) -> asyncpg.Record | None:
        """The oldest channel post still in the earlier layout. After two days it is left as it is."""
        return await self.pool.fetchrow(
            """SELECT j.id, j.source_chat_id, j.source_message_id, j.source_url, j.body, j.contacts, j.places,
                      j.posted_at, j.ad_age,
                      ARRAY(SELECT topic FROM job_topics WHERE job_id = j.id ORDER BY topic) AS topics
               FROM jobs j WHERE j.restyle = 'waiting' AND j.posted_at > now() - interval '2 days'
               ORDER BY j.id LIMIT 1"""
        )

    async def restyled(self, job_id: int, result: str) -> None:
        await self.pool.execute("UPDATE jobs SET restyle = $2 WHERE id = $1", job_id, result)

    async def next_review(self) -> asyncpg.Record | None:
        return await self.pool.fetchrow("SELECT * FROM jobs WHERE status = 'review' ORDER BY id LIMIT 1")

    async def review_job(self, job_id: int) -> asyncpg.Record | None:
        return await self.pool.fetchrow("SELECT * FROM jobs WHERE id = $1 AND status = 'review'", job_id)

    async def job_topics(self, job_id: int) -> set[str]:
        return {r["topic"] for r in await self.pool.fetch("SELECT topic FROM job_topics WHERE job_id = $1", job_id)}

    async def review_count(self) -> int:
        return await self.pool.fetchval("SELECT count(*) FROM jobs WHERE status = 'review'")

    async def approve(self, job_id: int, topics: set[str] | None = None) -> int | None:
        """Publish a job under review; None when another admin already decided."""
        async with self.pool.acquire() as con, con.transaction():
            updated = await con.fetchval(
                """UPDATE jobs SET status = 'published', cleared = true,
                          published_at = COALESCE(published_at, now())
                   WHERE id = $1 AND status = 'review' RETURNING id""", job_id
            )
            if updated is None:
                return None
            if topics is not None:
                await self._set_topics(con, job_id, topics)
            await self._number(con, job_id)
            return await self._queue_job(con, job_id)

    async def reject(self, job_id: int) -> bool:
        return bool(await self.pool.fetchval(
            "UPDATE jobs SET status = 'rejected' WHERE id = $1 AND status = 'review' RETURNING true", job_id
        ))

    # ---- sending ----

    async def claim(self) -> asyncpg.Record | None:
        """Take one due delivery. A user is served at most about once a second."""
        return await self.pool.fetchrow(
            f"""WITH due AS (
                   SELECT d.user_id, d.job_id FROM deliveries d JOIN users u ON u.id = d.user_id
                   JOIN jobs j ON j.id = d.job_id
                   WHERE d.status = 'pending' AND d.next_attempt_at <= now()
                     AND j.status = 'published' AND (d.asked OR NOT u.quiet OR NOT ({QUIET_NOW}))
                     AND u.state = 'active' AND u.next_send_at <= now()
                   ORDER BY d.next_attempt_at, d.job_id LIMIT 1
                   FOR UPDATE OF d, u SKIP LOCKED
               ), slot AS (
                   UPDATE users SET next_send_at = now() + interval '1.1 seconds'
                   WHERE id = (SELECT user_id FROM due)
               ), taken AS (
                   UPDATE deliveries d SET status = 'sending', attempts = attempts + 1,
                          lease_until = now() + make_interval(secs => $1)
                   FROM due WHERE d.user_id = due.user_id AND d.job_id = due.job_id
                   RETURNING d.user_id, d.job_id, d.attempts
               )
               SELECT t.user_id, t.attempts, {CARD.format(user="t.user_id")}
               FROM taken t JOIN jobs j ON j.id = t.job_id""",
            float(LEASE_SECONDS),
        )

    async def claim_broadcast(self) -> asyncpg.Record | None:
        """Take one due copy of a broadcast. Jobs go first, so this runs only when none is due."""
        return await self.pool.fetchrow(
            f"""WITH due AS (
                   SELECT d.user_id, d.broadcast_id FROM broadcast_deliveries d
                   JOIN users u ON u.id = d.user_id JOIN broadcasts b ON b.id = d.broadcast_id
                   WHERE d.status = 'pending' AND d.next_attempt_at <= now() AND b.status = 'sending'
                     AND NOT (u.quiet AND {QUIET_NOW}) AND u.state = 'active' AND u.next_send_at <= now()
                   ORDER BY d.next_attempt_at LIMIT 1
                   FOR UPDATE OF d, u SKIP LOCKED
               ), slot AS (
                   UPDATE users SET next_send_at = now() + interval '1.1 seconds'
                   WHERE id = (SELECT user_id FROM due)
               ), taken AS (
                   UPDATE broadcast_deliveries d SET status = 'sending', attempts = attempts + 1,
                          lease_until = now() + make_interval(secs => $1)
                   FROM due WHERE d.user_id = due.user_id AND d.broadcast_id = due.broadcast_id
                   RETURNING d.user_id, d.broadcast_id, d.attempts
               )
               SELECT t.*, b.from_chat_id, b.message_id, b.kind FROM taken t JOIN broadcasts b ON b.id = t.broadcast_id""",
            float(LEASE_SECONDS),
        )

    @staticmethod
    def _queue_of(item) -> tuple[str, str, int]:
        """(table, id column, id) of a claimed item. Fixed names only, so they are safe inside SQL."""
        if "broadcast_id" in item.keys():
            return "broadcast_deliveries", "broadcast_id", item["broadcast_id"]
        return "deliveries", "job_id", item["job_id"]

    async def mark_sent(self, item) -> None:
        table, column, key = self._queue_of(item)
        await self.pool.execute(
            f"""UPDATE {table} SET status = 'sent', sent_at = now(), last_error = NULL
                WHERE user_id = $1 AND {column} = $2""", item["user_id"], key
        )

    async def retry_later(self, item, seconds: float, error: str) -> None:
        """Back to the queue, unless the user stopped or blocked the bot meanwhile."""
        table, column, key = self._queue_of(item)
        await self.pool.execute(
            f"""UPDATE {table} d SET last_error = $4, next_attempt_at = now() + make_interval(secs => $3),
                       status = CASE WHEN u.state = 'active' THEN 'pending' ELSE 'cancelled' END
                FROM users u WHERE u.id = d.user_id AND d.user_id = $1 AND d.{column} = $2""",
            item["user_id"], key, float(seconds), error[:500],
        )

    async def mark_failed(self, item, error: str) -> None:
        table, column, key = self._queue_of(item)
        await self.pool.execute(
            f"UPDATE {table} SET status = 'failed', last_error = $3 WHERE user_id = $1 AND {column} = $2",
            item["user_id"], key, error[:500],
        )

    # ---- messages to everyone ----

    async def draft_broadcast(self, chat_id: int, message_id: int, kind: str | None = None) -> int:
        return await self.pool.fetchval(
            "INSERT INTO broadcasts (from_chat_id, message_id, kind) VALUES ($1, $2, $3) RETURNING id",
            chat_id, message_id, kind
        )

    async def start_broadcast(self, broadcast_id: int) -> bool:
        """Queue a draft for every active user. False when it already started, so a double tap is harmless."""
        async with self.pool.acquire() as con, con.transaction():
            if not await con.fetchval(
                "UPDATE broadcasts SET status = 'sending' WHERE id = $1 AND status = 'draft' RETURNING true", broadcast_id
            ):
                return False
            await con.execute(
                f"""INSERT INTO broadcast_deliveries (user_id, broadcast_id)
                    SELECT u.id, b.id FROM users u, broadcasts b WHERE b.id = $1 AND {AUDIENCE}""", broadcast_id
            )
            return True

    async def stop_broadcast(self, broadcast_id: int) -> None:
        await self.pool.execute(
            "UPDATE broadcasts SET status = 'stopped' WHERE id = $1 AND status IN ('draft', 'sending')", broadcast_id
        )

    async def broadcast(self, broadcast_id: int) -> asyncpg.Record | None:
        return await self.pool.fetchrow(
            f"""SELECT b.id, b.status, (SELECT count(*) FROM users u WHERE {AUDIENCE}) AS audience,
                      count(d.user_id) AS total,
                      count(*) FILTER (WHERE d.status = 'sent') AS sent,
                      count(*) FILTER (WHERE d.status = 'failed') AS failed
               FROM broadcasts b LEFT JOIN broadcast_deliveries d ON d.broadcast_id = b.id
               WHERE b.id = $1 GROUP BY b.id""", broadcast_id
        )

    async def finish_broadcasts(self) -> list[asyncpg.Record]:
        """Close broadcasts with nothing left to send, and return them once."""
        return await self.pool.fetch(
            """UPDATE broadcasts b SET status = 'done' WHERE status = 'sending' AND NOT EXISTS (
                   SELECT 1 FROM broadcast_deliveries WHERE broadcast_id = b.id AND status IN ('pending', 'sending'))
               RETURNING id,
                   (SELECT count(*) FROM broadcast_deliveries WHERE broadcast_id = b.id AND status = 'sent') AS sent,
                   (SELECT count(*) FROM broadcast_deliveries WHERE broadcast_id = b.id AND status = 'failed') AS failed"""
        )

    # ---- upkeep and numbers ----

    async def housekeeping(self, ttl_days: int) -> None:
        async with self.pool.acquire() as con, con.transaction():
            for table in ("deliveries", "broadcast_deliveries"):
                await con.execute(
                    f"""UPDATE {table} d SET
                            status = CASE WHEN u.state = 'active' THEN 'pending' ELSE 'cancelled' END
                        FROM users u WHERE u.id = d.user_id AND d.status = 'sending' AND d.lease_until < now()"""
                )
            await con.execute(
                """UPDATE deliveries d SET status = 'expired' FROM jobs j
                   WHERE j.id = d.job_id AND d.status = 'pending'
                     AND j.published_at < now() - make_interval(days => $1)""", ttl_days
            )
            await con.execute("DELETE FROM apply_requests WHERE status = 'draft' AND created_at < now() - interval '7 days'")
            await con.execute(
                "INSERT INTO heartbeat VALUES (1, now()) ON CONFLICT (id) DO UPDATE SET at = now()"
            )

    async def stats(self) -> asyncpg.Record:
        return await self.pool.fetchrow(
            """SELECT (SELECT count(*) FROM users WHERE state = 'active') AS active,
                      (SELECT count(*) FROM users WHERE state <> 'admin' AND created_at > now() - interval '1 day') AS joined,
                      (SELECT count(*) FROM users WHERE state = 'active' AND setup IS NOT NULL) AS unfinished,
                      (SELECT count(*) FROM users WHERE state = 'stopped') AS stopped,
                      (SELECT count(*) FROM users WHERE state = 'blocked') AS blocked,
                      (SELECT count(*) FROM users u WHERE state = 'active' AND NOT EXISTS
                          (SELECT 1 FROM user_topics WHERE user_id = u.id)) AS no_topics,
                      (SELECT count(*) FROM jobs WHERE status = 'published'
                          AND published_at > now() - interval '1 day') AS published,
                      (SELECT count(*) FROM jobs WHERE status = 'duplicate'
                          AND created_at > now() - interval '1 day') AS duplicates,
                      (SELECT count(*) FROM jobs WHERE status = 'review') AS review,
                      (SELECT count(*) FROM topups WHERE status = 'pending') AS topups,
                      (SELECT count(*) FROM cv_orders WHERE status IN ('new', 'working')) AS orders,
                      (SELECT count(*) FROM apply_requests WHERE status = 'new') AS to_apply,
                      (SELECT count(*) FROM deliveries WHERE status = 'sent'
                          AND sent_at > now() - interval '1 day') AS sent,
                      (SELECT count(*) FROM deliveries WHERE status IN ('pending', 'sending')) AS queued,
                      (SELECT count(*) FROM deliveries WHERE status = 'failed') AS failed,
                      (SELECT count(*) FROM applications WHERE applied_at > now() - interval '1 day') AS applied,
                      (SELECT count(*) FROM reports WHERE created_at > now() - interval '1 day') AS reports,
                      (SELECT extract(epoch FROM now() - min(read_at))::int / 60 FROM web_cursor) AS web_minutes"""
        )

    async def demand(self, limit: int = 12) -> list[asyncpg.Record]:
        """Domains by active subscribers, each with the jobs published in the last 7 days."""
        return await self.pool.fetch(
            """SELECT w.domain, w.users, (
                   SELECT count(DISTINCT j.id) FROM jobs j JOIN job_topics jt ON jt.job_id = j.id
                   WHERE j.status = 'published' AND j.published_at > now() - interval '7 days'
                     AND split_part(jt.topic, '.', 1) = w.domain) AS jobs
               FROM (SELECT split_part(ut.topic, '.', 1) AS domain, count(DISTINCT ut.user_id) AS users
                     FROM user_topics ut JOIN users u ON u.id = ut.user_id AND u.state = 'active'
                     GROUP BY 1) w
               ORDER BY w.users DESC, w.domain LIMIT $1""", limit
        )

    async def sources(self, limit: int = 8) -> list[asyncpg.Record]:
        """What brought the users of the last 30 days."""
        return await self.pool.fetch(
            """SELECT source, count(*) AS users FROM users
               WHERE state <> 'admin' AND created_at > now() - interval '30 days'
               GROUP BY source ORDER BY users DESC, source LIMIT $1""", limit
        )

    # ---- a link for each place the bot is posted in ----

    async def add_link(self, name: str, alias: str | None = None) -> int:
        """The id of the link of this group (alias: its Facebook id), or of this name. Made now if missing."""
        async with self.pool.acquire() as con, con.transaction():
            await con.execute("LOCK TABLE links IN SHARE ROW EXCLUSIVE MODE")  # numbers stay without gaps
            if alias:
                known = await con.fetchval(
                    "UPDATE links SET name = $2, hidden = false WHERE alias = $1 RETURNING id", alias, name)
            else:
                known = await con.fetchval(
                    "SELECT id FROM links WHERE lower(name) = lower($1) AND NOT hidden ORDER BY id LIMIT 1", name)
            if known:
                return known
            number = await con.fetchval("SELECT COALESCE(max(id), 0) + 1 FROM links")
            code = f"{number:02d}"
            await con.execute("INSERT INTO links (id, code, name, alias) VALUES ($1, $2, $3, $4)", number, code, name, alias)
            await con.execute("UPDATE users SET source = $1 WHERE source = $2", code, alias)
            return number

    async def seed_links(self, groups: list[tuple[str, str]]) -> None:
        """Groups that come with the bot. What the admin renamed or removed stays as it is."""
        for name, alias in groups:
            if not await self.pool.fetchval("SELECT 1 FROM links WHERE alias = $1", alias):
                await self.add_link(name, alias)

    async def link_code(self, source: str) -> str:
        """What to store for a link's ending: 01 for "01", "1" or the group's Facebook id."""
        return await self.pool.fetchval(
            "SELECT code FROM links WHERE code = $1 OR alias = $2 ORDER BY code = $1 DESC LIMIT 1",
            source.zfill(2) if source.isdigit() else source, source,
        ) or source

    async def links(self, link_id: int | None = None, best_first: bool = False) -> list[asyncpg.Record]:
        """The links by number, with what each one brought."""
        return await self.pool.fetch(
            f"""SELECT l.id, l.code, l.name, l.starts, count(u.id) AS joined,
                      count(u.id) FILTER (WHERE u.created_at > now() - interval '1 day') AS today,
                      count(u.id) FILTER (WHERE u.created_at > now() - interval '7 days') AS week,
                      count(u.id) FILTER (WHERE u.state = 'active') AS active,
                      count(u.id) FILTER (WHERE EXISTS (SELECT 1 FROM user_topics WHERE user_id = u.id)) AS chose,
                      count(u.id) FILTER (WHERE u.in_channel) AS inside,
                      to_char(l.created_at AT TIME ZONE 'Africa/Cairo', 'FMDD/FMMM/YYYY') AS day
               FROM links l LEFT JOIN users u ON u.source = l.code AND u.state <> 'admin'
               WHERE NOT l.hidden AND ($1::int IS NULL OR l.id = $1)
               GROUP BY l.id ORDER BY {'joined DESC,' if best_first else ''} l.id""", link_id
        )

    async def link_names(self) -> dict[str, str]:
        return {r["code"]: r["name"] for r in await self.pool.fetch("SELECT code, name FROM links")}

    async def count_start(self, code: str) -> None:
        await self.pool.execute("UPDATE links SET starts = starts + 1 WHERE code = $1", code)

    async def hide_link(self, link_id: int) -> None:
        await self.pool.execute("UPDATE links SET hidden = true WHERE id = $1", link_id)
