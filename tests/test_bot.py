import asyncio
import re
from datetime import datetime, timedelta, timezone
from html import unescape
from pathlib import Path

import pytest
from aiogram.methods import CopyMessage, DeleteMessage, EditMessageText, SendMessage, SendPhoto
from aiogram.exceptions import (
    TelegramBadRequest, TelegramConflictError, TelegramForbiddenError, TelegramNetworkError, TelegramRetryAfter, TelegramUnauthorizedError,
)

from aiogram.types import ForceReply, InlineKeyboardMarkup, ReplyKeyboardRemove

from jobsbot import cv
from jobsbot import screens as ui
from jobsbot.channel import ChannelEditor
from jobsbot.check import run_checks
from jobsbot.config import Settings
from jobsbot import db as database
from jobsbot.invite import CannotCheck, Inviter
from jobsbot.direction import RLM, right_to_left_messages
from jobsbot.groups import GROUPS
from jobsbot.import_old import import_state
from jobsbot.ingest import ingest_channel_post
from jobsbot.polling import Poller
from jobsbot.sender import Sender
from jobsbot.template import posted_on
from jobsbot.web import WebReader
from tests.conftest import ADMIN, ANGULAR, CIVIL, FRONTEND, PROGRAMMING
from tests.conftest import REACT as R

REACT = "مطلوب React Developer {}\nhr@acme.com"


@pytest.fixture
def sender(bot, db, taxonomy):
    return Sender(bot, db, taxonomy, rate=30)


@pytest.fixture
def feed(bot, dp):
    async def go(*updates):
        for u in updates:
            await dp.feed_update(bot, u)
    return go


@pytest.fixture
def post(db, settings, taxonomy, make):
    async def go(text, **kw):
        await ingest_channel_post(make.post(text, **kw).channel_post, db, settings, taxonomy)
    return go


def TelegramNetworkErrorOnce(method):
    return TelegramNetworkError(method, "timeout")


def forbidden(method):
    return TelegramForbiddenError(method, "blocked")


async def drain(db, sender):
    """Send everything pending, skipping the waits between messages."""
    for _ in range(300):
        await db.pool.execute("UPDATE users SET next_send_at = now()")
        for table in ("deliveries", "broadcast_deliveries"):
            await db.pool.execute(f"UPDATE {table} SET next_attempt_at = now() WHERE status = 'pending'")
        sender.limiter.next_at = 0
        if not await sender.step():
            return
    raise AssertionError("queue never drained")


async def subscribe(feed, make, user, *topics):
    await feed(make.text(user, "/start"), make.press(user, "setup:later"), *(make.press(user, f"t:{t}") for t in topics))


def jobs(tg, user):
    return [t for t in tg.sent(user) if "hr@" in t or "010" in t]


async def statuses(db):
    return [r["status"] for r in await db.pool.fetch("SELECT status FROM deliveries ORDER BY job_id, user_id")]


# ---- selections ----

async def test_choosing_react_does_not_bring_angular(feed, make, post, db, sender, tg):
    await subscribe(feed, make, 1, R)
    await subscribe(feed, make, 2, ANGULAR)
    await post(REACT.format(1))
    await drain(db, sender)
    assert len(jobs(tg, 1)) == 1 and jobs(tg, 2) == []


async def test_whole_domain_minus_one_then_cleared(feed, make, post, db, sender, tg):
    await subscribe(feed, make, 1)
    await feed(make.press(1, f"w:{PROGRAMMING}"))
    assert await db.topics(1) == {PROGRAMMING}
    await feed(make.press(1, f"t:{R}"))
    topics = await db.topics(1)
    assert ANGULAR in topics and R not in topics and FRONTEND not in topics and "f9.s2" in topics
    await post(REACT.format(1))
    await post("مطلوب Angular Developer\nhr@acme.com")
    await drain(db, sender)
    assert ["Angular" in t for t in jobs(tg, 1)] == [True]
    await feed(make.press(1, f"w:{PROGRAMMING}"), make.press(1, f"w:{PROGRAMMING}"))
    assert await db.topics(1) == set()
    await post(REACT.format(2))
    await drain(db, sender)
    assert len(jobs(tg, 1)) == 1


async def test_levels(feed, make, post, db, sender, tg):
    await subscribe(feed, make, 1, R)
    await subscribe(feed, make, 2, FRONTEND)
    await feed(make.text(3, "/start"), make.press(3, "setup:later"), make.press(3, f"w:{PROGRAMMING}"))
    await post("مطلوب Frontend Developer\nhr@acme.com")  # no framework named
    await post("مطلوب مبرمج\nhr@acme.com")  # domain only
    await drain(db, sender)
    assert [len(jobs(tg, u)) for u in (1, 2, 3)] == [1, 1, 2]


async def test_domain_only_job_follows_the_general_setting(feed, make, post, db, sender, tg):
    await subscribe(feed, make, 1, CIVIL)
    await subscribe(feed, make, 2, CIVIL)
    await feed(make.press(1, "gen"))
    await post("مطلوب مهندسين\nhr@acme.com")
    await drain(db, sender)
    assert len(jobs(tg, 1)) == 1 and jobs(tg, 2) == []


# ---- stop ----

async def test_stop_cancels_the_queue_for_good(feed, make, post, db, sender, tg):
    await subscribe(feed, make, 1, R)
    for i in range(30):
        await post(REACT.format(i))
    await feed(make.text(1, "/stop"))
    await drain(db, sender)
    await feed(make.text(1, "/start"))
    await drain(db, sender)
    assert jobs(tg, 1) == []
    await feed(make.press(1, "latest"))
    await drain(db, sender)
    assert len(jobs(tg, 1)) == 5


async def test_delete_me_removes_everything(feed, make, post, db):
    await subscribe(feed, make, 1, R)
    await post(REACT.format(1))
    await feed(make.press(1, "delete"))
    for table in ("users", "user_topics", "deliveries"):
        assert await db.pool.fetchval(f"SELECT count(*) FROM {table}") == 0


# ---- sending ----

async def test_429_and_network_errors_lose_nothing(feed, make, post, db, sender, tg):
    await subscribe(feed, make, 1, R)
    await post(REACT.format(1))
    tg.errors = [
        lambda m: TelegramRetryAfter(m, "slow down", 7),
        *[lambda m: TelegramNetworkError(m, "down")] * 12,
    ]
    sender.limiter.next_at = 0
    await sender.step()
    import time
    assert sender.limiter.next_at - time.monotonic() > 7
    await drain(db, sender)
    assert len(jobs(tg, 1)) == 1 and await statuses(db) == ["sent"]


async def test_blocked_user_leaves_the_queue(feed, make, post, db, sender, tg):
    await subscribe(feed, make, 1, R)
    await subscribe(feed, make, 2, R)
    await post(REACT.format(1))
    await post(REACT.format(2))
    tg.errors = [lambda m: TelegramForbiddenError(m, "bot was blocked by the user")]
    await drain(db, sender)
    blocked = await db.pool.fetchval("SELECT id FROM users WHERE state = 'blocked'")
    assert jobs(tg, blocked) == [] and len(jobs(tg, 3 - blocked)) == 2


async def test_one_bad_message_does_not_stop_others(feed, make, post, db, sender, tg):
    await subscribe(feed, make, 1, R)
    await post(REACT.format(1))
    await post(REACT.format(2))
    tg.errors = [lambda m: TelegramBadRequest(m, "message is too weird")]
    await drain(db, sender)
    assert await statuses(db) == ["failed", "sent"]


async def test_revoked_token_stops_the_bot(feed, make, post, db, sender, tg):
    await subscribe(feed, make, 1, R)
    await post(REACT.format(1))
    tg.errors = [lambda m: TelegramUnauthorizedError(m, "Unauthorized")]
    with pytest.raises(TelegramUnauthorizedError):
        await asyncio.wait_for(sender.run(), 5)
    assert await statuses(db) == ["pending"]


async def test_crash_mid_send_is_recovered(feed, make, post, db, sender, tg):
    await subscribe(feed, make, 1, R)
    await post(REACT.format(1))
    await db.claim()
    await drain(db, sender)
    assert jobs(tg, 1) == []
    await db.pool.execute("UPDATE deliveries SET lease_until = now() - interval '1 second'")
    await db.housekeeping(3)
    await drain(db, sender)
    assert len(jobs(tg, 1)) == 1


async def test_concurrent_workers_send_each_job_once(feed, make, post, db, bot, taxonomy, tg):
    for user in range(1, 21):
        await subscribe(feed, make, user, R)
    await post(REACT.format(1))
    fast = Sender(bot, db, taxonomy, rate=1000, idle=0.05)
    workers = [asyncio.create_task(fast.run()) for _ in range(8)]
    for _ in range(100):
        if set(await statuses(db)) == {"sent"}:
            break
        await asyncio.sleep(0.05)
    fast.stopping = True
    await asyncio.gather(*workers)
    assert [len(jobs(tg, u)) for u in range(1, 21)] == [1] * 20


async def test_same_user_is_paced(feed, make, post, db, sender):
    await subscribe(feed, make, 1, R)
    await post(REACT.format(1))
    await post(REACT.format(2))
    assert await db.claim() is not None
    assert await db.claim() is None


async def test_old_jobs_expire(feed, make, post, db, sender, tg):
    await subscribe(feed, make, 1, R)
    await post(REACT.format(1))
    await db.pool.execute("UPDATE jobs SET published_at = now() - interval '4 days'")
    await db.housekeeping(3)
    assert await statuses(db) == ["expired"]


# ---- ingestion ----

async def test_duplicates_and_repeats(feed, make, post, db, settings, taxonomy, sender, tg):
    await subscribe(feed, make, 1, R)
    update = make.post(REACT.format(1))
    for _ in range(2):
        await ingest_channel_post(update.channel_post, db, settings, taxonomy)
    await asyncio.gather(*(post("🔥 " + REACT.format(1)) for _ in range(4)))
    await drain(db, sender)
    assert len(jobs(tg, 1)) == 1
    assert await db.pool.fetchval("SELECT count(*) FROM jobs WHERE status = 'duplicate'") == 4


async def test_caption_username_source_and_hidden_link(feed, make, post, db, sender, tg):
    await subscribe(feed, make, 1, R)
    await post("مطلوب React Developer قدم هنا", field="caption", chat_id=-5, username="Jobs_EG",
               caption_entities=[{"type": "text_link", "offset": 22, "length": 7, "url": "https://x.com/apply"}])
    await post(REACT.format("other channel"), chat_id=-6)
    await drain(db, sender)
    [text] = [t for t in tg.sent(1) if "React Developer" in t]
    assert "https://x.com/apply" in text 


async def test_poller_keeps_posts_while_the_database_is_down(bot, dp, tg, make):
    tg.updates = [make.post(REACT.format(i)) for i in range(30)]
    stored, broken = [], True

    async def on_post(message):
        if broken and len(stored) == 3:
            raise OSError("database down")
        stored.append(message.message_id)

    poller = Poller(bot, dp, on_post, retry=0)
    with pytest.raises(OSError):
        await poller.step()
    assert poller.offset is None
    broken = False
    await poller.step()
    assert set(stored) == {u.channel_post.message_id for u in tg.updates}
    assert poller.offset == tg.updates[-1].update_id + 1


async def test_poller_survives_a_failing_handler(bot, dp, tg, make, db):
    tg.updates = [make.press(1, "r:bad"), make.text(2, "/start"), make.press(ADMIN, "r:ok:notanumber"), make.text(ADMIN, "/start")]
    await Poller(bot, dp, None).step()
    assert tg.sent(2) and tg.sent(ADMIN)


# ---- admin ----

async def test_review_flow(feed, make, post, db, sender, tg):
    await subscribe(feed, make, 1, R)
    await post("شغل كويس جدا\nhr@acme.com")
    await feed(make.text(ADMIN, "/review"))
    job_id = await db.pool.fetchval("SELECT id FROM jobs")
    assert "مراجعة" in tg.last_view().text
    await feed(make.press(ADMIN, f"r:cat:{job_id}"), make.press(ADMIN, f"r:sec:{job_id}:tech"))
    await feed(make.press(ADMIN, f"r:dom:{job_id}:{PROGRAMMING}"))
    await feed(make.press(ADMIN, f"r:set:{job_id}:{R}"))
    await feed(make.press(ADMIN, f"r:no:{job_id}"))
    assert "خلاص" in tg.alerts()[-1]
    await drain(db, sender)
    assert len(jobs(tg, 1)) == 1


async def test_job_without_contact_waits_for_review(feed, make, post, db):
    await subscribe(feed, make, 1, R)
    await post("مطلوب React Developer")
    assert await db.review_count() == 1 and await statuses(db) == []
    await feed(make.press(ADMIN, "r:ok:1"))
    assert await statuses(db) == ["pending"]


async def test_admin_commands_are_closed_to_users(feed, make, post, db, tg):
    await post("شغل كويس جدا\nhr@acme.com")
    await feed(make.press(5, "r:ok:1"), make.text(5, "/stats"), make.text(5, "/post " + REACT))
    assert await db.review_count() == 1
    assert await db.pool.fetchval("SELECT count(*) FROM jobs") == 1
    assert not any("الطابور" in t for t in tg.sent(5))


async def test_admin_post_and_stats(feed, make, db, tg):
    await feed(make.text(ADMIN, "/post " + REACT.format(1)), make.text(ADMIN, "/stats"))
    assert "اتنشر" in tg.sent(ADMIN)[0] and "وظايف اتنشرت: 1" in tg.sent(ADMIN)[1]


def pressed(view):
    """callback_data -> label of every button on a screen."""
    return {b.callback_data: b.text for row in view.reply_markup.inline_keyboard for b in row if b.callback_data}


async def test_every_reachable_button_works(feed, make, tg, db, taxonomy):
    """Walk the whole bot like a user would, pressing each button once."""
    await subscribe(feed, make, 1, "f9.s1.c1", "f58.s5")
    seen, queue = set(), list(pressed(tg.last_view()))
    while queue:
        data = queue.pop()
        if data in seen or data == "find" or data.startswith(("t:", "w:", "x:", "pl:", "work:", "exp:", "setup")) or data in ("delete", "cleared"):
            continue
        seen.add(data)
        before = len(tg.calls)
        await feed(make.press(1, data))
        assert len(tg.calls) > before, data
        if data != "latest":
            view = tg.last_view()
            assert len(view.text) < 4096
            assert not set("➕➖✖✔") & set(view.text + "".join(pressed(view).values()))  # unreadable on a dark theme
            queue += pressed(view)
            assert all(len(d.encode()) <= 64 for d in pressed(view))
            if data != "home":
                assert "home" in pressed(view) or data in ("del", "clear", "resume"), f"dead end at {data}"
    assert {f"d:{d.key}" for d in taxonomy.domains} <= seen
    assert await db.topics(1) == {"f9.s1.c1", "f58.s5"}


async def test_unknown_or_old_buttons_are_harmless(feed, make, tg, db):
    await subscribe(feed, make, 1)
    for data in ["junk", "p:0", "d:nope", "t:nope", "t:f9", "w:nope", "s:nope", "mine:x", "x:nope:z", "done", "clear"]:
        await feed(make.press(1, data))
        assert pressed(tg.last_view()), data
    assert await db.topics(1) == set()


async def test_first_time_journey(feed, make, tg, db):
    await feed(make.text(1, "/start"))
    assert "أهلًا" in tg.last_view().text and "setup" in pressed(tg.last_view())
    await feed(make.press(1, "setup:later"))
    await feed(make.press(1, "sec"))
    first = pressed(tg.last_view())
    assert "done" not in first and {"d:f58", "d:f9", "s:design"} <= set(first)  # one domain: straight to it
    await feed(make.press(1, "s:design"))
    assert {"d:f30", "d:f23", "sec"} <= set(pressed(tg.last_view()))
    await feed(make.press(1, "s:office"))  # a button of the old, combined menu
    assert set(pressed(tg.last_view())) == set(first)
    await feed(make.press(1, "d:f58"))
    assert "sec" in pressed(tg.last_view()) and pressed(tg.last_view())["t:f58.s7"].startswith("⬜")
    await feed(make.press(1, "t:f58.s7"))
    assert pressed(tg.last_view())["t:f58.s7"].startswith("✅") and "(1)" in pressed(tg.last_view())["done"]
    assert "اتضاف" in tg.alerts()[-1]
    await feed(make.press(1, "d:f9.s1"), make.press(1, f"t:{R}"))
    assert pressed(tg.last_view())["d:f9"] == "🔙 رجوع"
    await feed(make.press(1, "done"))
    assert "فرونت إند (React)" in tg.last_view().text and "محاسب عام" in tg.last_view().text
    await feed(make.press(1, "mine"), make.press(1, "x:f58.s7:0"))
    assert await db.topics(1) == {R}
    await feed(make.press(1, "clear"))
    assert await db.topics(1) == {R}  # asks first
    await feed(make.press(1, "cleared"))
    assert await db.topics(1) == set()


async def test_buttons_live_in_the_chat_only(feed, make, tg, db):
    await feed(make.text(1, "/start"), make.text(1, "/latest"), make.text(1, "محاسب"), make.press(1, "home"))
    assert all(isinstance(c.reply_markup, InlineKeyboardMarkup) for c in tg.calls if isinstance(c, SendMessage))
    assert len(tg.sent(1)) == 3  # one answer to each message, nothing extra


@pytest.mark.parametrize("first", ["press", "text"])
async def test_old_bottom_keyboard_is_removed_once(feed, make, tg, db, first):
    await feed(make.text(1, "/start"))
    await db.pool.execute("UPDATE users SET old_keyboard = true")
    await feed(make.press(1, "home") if first == "press" else make.text(1, ui.SAVED))
    await feed(make.press(1, "set"), make.text(1, "/mine"))
    assert sum(isinstance(getattr(c, "reply_markup", None), ReplyKeyboardRemove) for c in tg.calls) == 1


async def test_old_keyboard_words_are_not_a_search(feed, make, tg):
    await subscribe(feed, make, 1, R)
    for text, expected in [(ui.LATEST, "وظايف"), (ui.MINE, "تخصصاتي"), ("➕ إضافة تخصص", "اختيار التخصص"), (ui.SETTINGS, "الإعدادات"),
                           (ui.SAVED, "المحفوظة"), (ui.PLACE, "المحافظات")]:
        await feed(make.text(1, text))
        assert expected in tg.last_view().text and "نتايج" not in tg.last_view().text


async def test_editing_from_a_job_keeps_the_job(feed, make, post, db, sender, tg):
    await subscribe(feed, make, 1, R)
    await post("مطلوب React Developer\n📞 01012345678\n📩 واتساب: https://wa.me/201012345678", chat_id=-5, username="Jobs_EG")
    await drain(db, sender)
    job = tg.last_view()
    assert "رابط التقديم / https://wa.me/201012345678" in job.text and "📞 01012345678" in job.text
    urls = [b.url for row in job.reply_markup.inline_keyboard for b in row if b.url]
    assert urls[0] == "https://wa.me/201012345678" and urls[1].startswith("https://t.me/Jobs_EG/")
    await feed(make.press(1, "new:mine"))
    assert isinstance(tg.last_view(), SendMessage) and "تخصصاتي" in tg.last_view().text


OLD_POST = """محاسب عام & مراجع — راتب 9,000 جنيه

شركة النور

مدينة نصر

📞 01012345678

📩 واتساب https://wa.me/201012345678

📧 hr@acme.com

🔗 https://facebook.com/groups/1/permalink/2/

نزل: من ساعة

لمزيد من الوظائف تابعنا على

https://t.me/wazaef_egypt"""
NEW_POST = """💼 <b>محاسب عام & مراجع</b>
📋 فرصة عمل في مجال المحاسبة في القاهرة. الراتب: 9,000 جنيه

🏢 شركة النور
📍 مدينة نصر

📞 01012345678
📩 رابط التقديم / https://wa.me/201012345678
📧 الإيميل / hr@acme.com

🔗 رابط الإعلان / https://facebook.com/groups/1/permalink/2/

⏳ نزل: منذ {}
🗓 تاريخ نشر الوظيفة / {}

لمزيد من الوظائف تابعنا على
https://t.me/wazaef_egypt"""


@pytest.fixture
def channel():
    return Settings(_env_file=None, bot_token="1:x", database_url="x", source_channels="@wazaef_egypt")


async def test_one_layout_in_the_bot_and_the_channel(feed, make, db, sender, tg, bot, taxonomy, channel):
    await subscribe(feed, make, 1)
    await feed(make.press(1, "w:f58"))
    await ingest_channel_post(make.post(OLD_POST, chat_id=-5, username="wazaef_egypt").channel_post, db, channel, taxonomy)
    await ingest_channel_post(make.post("إعلان عن القناة 01012345678", chat_id=-5, username="wazaef_egypt").channel_post, db, channel, taxonomy)
    posted = await db.pool.fetchval("UPDATE jobs SET posted_at = posted_at - interval '2 hours' RETURNING posted_at")
    date = posted_on(posted - timedelta(hours=1))
    await drain(db, sender)
    job = tg.last_view()
    assert unescape(job.text) == "<b>محاسبة #1</b>\n\n" + NEW_POST.format("3 ساعات", date)
    urls = {b.text: b.url for row in job.reply_markup.inline_keyboard for b in row if b.url}
    assert urls["📩 رابط التقديم"] == "https://wa.me/201012345678"
    assert urls["🔗 رابط الإعلان"] == "https://facebook.com/groups/1/permalink/2"

    editor = ChannelEditor(bot, db, channel, taxonomy, None)
    assert await editor.step() and not await editor.step()  # once, and only the job post
    edit = tg.calls[-1]
    assert isinstance(edit, EditMessageText) and edit.chat_id == -5
    assert unescape(edit.text) == NEW_POST.format("3 ساعات", date)
    # The edited post, met again by a bot that lost its database: same ad, and not edited again.
    await ingest_channel_post(make.post(re.sub("</?b>", "", unescape(edit.text)), chat_id=-5, username="wazaef_egypt").channel_post, db, channel, taxonomy)
    assert await db.pool.fetchval("SELECT status FROM jobs ORDER BY id DESC LIMIT 1") == "duplicate"
    assert not await editor.step()


async def test_channel_editing_refused_or_off(make, db, tg, bot, taxonomy, channel, monkeypatch):
    told = []

    async def tell(_bot, _settings, text):
        told.append(text)

    async def refuse(*_, **__):
        raise TelegramBadRequest(None, "Bad Request: message can't be edited")
    for i in (1, 2):
        await ingest_channel_post(make.post(OLD_POST.replace("/2/", f"/{i}/"), chat_id=-5, username="wazaef_egypt").channel_post, db, channel, taxonomy)
    monkeypatch.setattr(type(bot), "edit_message_text", refuse)
    editor = ChannelEditor(bot, db, channel, taxonomy, tell)
    assert await editor.step() and await editor.step() and not await editor.step()
    assert len(told) == 1 and "wazaef_egypt" in told[0]
    off = channel.model_copy(update={"channel_format": False})
    await ingest_channel_post(make.post(OLD_POST.replace("/2/", "/9/"), chat_id=-5, username="wazaef_egypt").channel_post, db, off, taxonomy)
    assert not await editor.step()


async def test_link_fingerprint_upgrade_matches_the_code(post, db):
    await post("مطلوب محاسب\n📞 01012345678\n\n🔗 https://facebook.com/groups/1/permalink/2/")
    right = await db.pool.fetchval("UPDATE jobs SET fingerprint = 'text' FROM jobs old WHERE old.id = jobs.id RETURNING old.fingerprint")
    sql = Path(ui.__file__).parent / "migrations" / "009_link_fingerprints.sql"
    await db.pool.execute(sql.read_text(encoding="utf-8"))
    assert await db.pool.fetchval("SELECT fingerprint FROM jobs") == right
    await post("محاسب للتعيين\n📞 01012345678\n\n🔗 https://facebook.com/groups/1/permalink/2/")
    assert await db.pool.fetchval("SELECT status FROM jobs ORDER BY id DESC LIMIT 1") == "duplicate"


async def test_numbers_follow_each_domain(feed, make, post, db, sender, tg):
    await subscribe(feed, make, 1)
    await subscribe(feed, make, 2)
    await feed(make.press(1, "w:f58"), make.press(2, "w:f59"))
    await post("مطلوب محاسب\nhr@a.com")
    await post("مطلوب محاسب\nhr@a.com")  # a duplicate takes no number
    await post("مطلوب محامي\nhr@b.com")
    await post("مطلوب محاسب ومحامي\nhr@c.com")
    await post("محاسب ثالث")  # no contact: waits for the admin, and is numbered when published
    held = await db.pool.fetchval("SELECT id FROM jobs WHERE status = 'review'")
    await post("مطلوب محاسب رابع\nhr@d.com")
    await db.approve(held)
    await db.pool.execute("UPDATE jobs SET status = 'review' WHERE id = 1")
    await db.approve(1)  # published again: same number
    await drain(db, sender)

    def numbers(user):
        return sorted(t.split("\n")[0] for t in tg.sent(user) if t.startswith("<b>") and "#" in t.split("\n")[0])
    assert numbers(1) == [f"<b>محاسبة #{n}</b>" for n in (1, 2, 3, 4)]
    assert numbers(2) == ["<b>محاماة #1</b>", "<b>محاماة #2</b>"]


async def test_typing_a_profession(feed, make, tg, db):
    await feed(make.text(1, "/start"), make.text(1, "فني تكييف"))
    data = [b.callback_data for row in tg.last_view().reply_markup.inline_keyboard for b in row]
    assert data[0].startswith("t:f53.")
    await feed(make.press(1, data[0]))
    assert await db.topics(1) == {data[0][2:]}
    await feed(make.text(1, "زعبلة"))
    assert "ملقتش" in tg.last_view().text


async def test_live_search(feed, make, tg, db):
    tg.live = True
    await feed(make.text(1, "/start"), make.press(1, "setup"))
    top = tg.last_view().reply_markup.inline_keyboard[0]
    assert len(top) == 1 and top[0].switch_inline_query_current_chat == "" and top[0].callback_data is None

    async def results(text, **where):
        await feed(make.typing(1, text, **where))
        return tg.calls[-1].results
    assert len(await results("")) == 30 and await results("محاسب", chat_type="group") == []
    assert (await results("زعبلة"))[0].id == "none"
    first = (await results("موشن جرفيك"))[0]
    assert "موشن" in first.title
    await feed(make.text(1, first.input_message_content.message_text))
    assert await db.topics(1) == {"f30.s2"}
    assert "الخطوة 1 من 5" in tg.last_view().text and "setup:to:2" in pressed(tg.last_view())
    await feed(make.text(1, first.input_message_content.message_text))
    assert await db.topics(1) == {"f30.s2"}  # picking it again does not remove it
    assert (await results("موشن"))[0].title.startswith("✅")
    await feed(make.text(1, "بترول وغاز"))  # a whole domain is opened, not chosen
    assert "t:f78.s1" in pressed(tg.last_view()) and await db.topics(1) == {"f30.s2"}


async def test_search_button_without_inline_mode(feed, make, tg):
    await subscribe(feed, make, 1)
    await feed(make.press(1, "sec"))
    assert next(iter(pressed(tg.last_view()))) == "find"
    await feed(make.press(1, "find"))
    assert isinstance(tg.last_view().reply_markup, ForceReply)
    await feed(make.text(1, "محسب تكاليف"))
    assert "t:f58.s8" in pressed(tg.last_view()) or "محاسب تكاليف" in labels(tg.last_view())


async def test_ads_breaking_the_rules_wait_and_promos_are_dropped(feed, make, post, db):
    await subscribe(feed, make, 1, R)
    await post("مطلوب React Developer\nhr@acme.com\nرسوم التقديم 200 جنيه")
    await post("عايز وظايف على مقاسك؟\nhttps://t.me/JopsEgyptBot")
    assert await db.pool.fetch("SELECT review_reason FROM jobs") == [("rules",)]
    await post("مطلوب React Developer بدون رسوم\nhr@acme.com")
    assert await statuses(db) == ["pending"]


async def test_same_ad_link_is_a_duplicate(post, db):
    ad = "{}\n📞 01012345678\n🔗 لينك الإعلان: https://www.facebook.com/groups/1/posts/2\nنزل: {}"
    await post(ad.format("مطلوب محاسب", "من ساعة"))
    await post(ad.format("محاسب للتعيين", "من يوم"))
    rows = await db.pool.fetch("SELECT status, body, contacts FROM jobs ORDER BY id")
    assert [r["status"] for r in rows] == ["published", "duplicate"]
    assert "نزل" not in rows[0]["body"] and rows[0]["contacts"] == ["01012345678"]


# ---- moving from the old bot ----

async def test_import_old_subscribers(db, taxonomy):
    state = {"subscribers": {
        "11": {"active": True, "subs": [{"field": "f9", "specs": ["f9s3", "f9s1c1"]}, {"field": "f59", "specs": []},
                                        {"field": "custom", "label": "فني تكييف"}]},
        "12": {"active": False, "subs": [{"field": "custom", "label": "زعبلة"}]},
        "-5": {"active": True, "subs": []},
    }}
    report = await import_state(state, db, taxonomy)
    assert await db.topics(11) == {"f9.s3", R, "f59", "f53.s3"}
    assert (await db.user(12))["state"] == "stopped" and "NOT moved" in report[1] and "skipped" in report[2]
    assert "already" in (await import_state(state, db, taxonomy))[0]


# ---- places, saved jobs, reports, quiet hours ----

async def test_governorate_filter(feed, make, post, db, sender, tg):
    for user, place in [(1, "pl:cairo"), (2, "pl:alex"), (3, "pl:all")]:
        await subscribe(feed, make, user, R)
        await feed(make.press(user, place))
    await post("مطلوب React Developer\nالمعادي\nhr@a.com")
    await post("مطلوب React Developer خبرة\nhr@b.com")
    await post("مطلوب React Developer من البيت\nشغل من البيت\nبالمعادي\nhr@c.com")
    await drain(db, sender)
    assert [len(jobs(tg, u)) for u in (1, 2, 3)] == [3, 2, 3]
    await feed(make.press(2, "latest"))
    await drain(db, sender)
    assert len(jobs(tg, 2)) == 2  # "latest" respects the place too
    await feed(make.press(2, "pl:cairo"), make.press(2, "pl:alex"))
    assert (await db.user(2))["places"] == ["cairo"]
    await feed(make.press(2, "pl:all"), make.press(2, "pl:nowhere"))
    assert (await db.user(2))["places"] == []


def labels(view):
    return " ".join(b.text for row in view.reply_markup.inline_keyboard for b in row)


async def test_guided_setup_from_start_to_finish(feed, make, post, db, sender, tg):
    async def press(data):
        assert data in pressed(tg.last_view()), (data, pressed(tg.last_view()))  # only buttons really on screen
        await feed(make.press(1, data))
        return tg.last_view()

    await feed(make.text(1, "/start"))
    view = await press("setup")
    assert "الخطوة 1 من 5" in view.text and "من 3" not in view.text
    assert not {"home", "done", "setup:to:2"} & set(pressed(view))  # no way on without a specialty
    view = await press("d:f58")
    assert "الخطوة 1 من 5" in view.text and "sec" in pressed(view)
    view = await press("t:f58.s7")
    assert "setup:to:2" in pressed(view)
    await post("مطلوب محاسب\nhr@a.com")
    await drain(db, sender)
    assert jobs(tg, 1) == []  # nothing interrupts the steps
    assert "الخطوة 2 من 5" in (await press("setup:to:2")).text
    assert "✅ القاهرة" in labels(await press("pl:cairo"))
    assert "الخطوة 3 من 5" in (await press("setup:to:3")).text
    view = await press("exp:2")
    assert "الخطوة 3 من 5" in view.text  # more than one may be chosen
    view = await press("exp:5")
    assert {"✅ سنة لسنتين", "✅ 3 لـ 5 سنين"} <= set(pressed(view).values())
    await press("exp:5")
    assert "الخطوة 4 من 5" in (await press("setup:to:4")).text
    assert "✅ بارت تايم" in labels(await press("work:part"))
    assert "الخطوة 5 من 5" in (await press("setup:to:5")).text
    assert "✅ ساعات الهدوء" in labels(await press("quiet"))
    view = await press("setup:to:6")
    for part in ("محاسب عام", "القاهرة", "سنة لسنتين", "بارت تايم", "ساعات الهدوء:</b> شغالة", "وظيفة واحدة"):
        assert part in view.text
    view = await press("setup:edit:3")
    assert "تعديل" in view.text and "setup:to:6" in pressed(view)
    await press("exp:0")
    assert "معنديش خبرة، سنة لسنتين" in (await press("setup:to:6")).text  # back at the review
    await press("setup:edit:1")
    await press("d:f58")
    await press("setup:to:6")
    view = await press("setup:done")
    assert "حسابك اتفعّل" in view.text and (await db.user(1))["setup"] is None
    await press("latest")
    await drain(db, sender)
    assert len(jobs(tg, 1)) == 1
    await feed(make.press(1, "setup:to:3"))  # a stale button does not reopen it
    assert (await db.user(1))["setup"] is None and "الرئيسية" in tg.last_view().text
    await feed(make.press(1, "set"))
    assert "الخطوة 1 من 5" in (await press("setup")).text  # and it can be run again


async def test_setup_double_taps_and_shortcuts(feed, make, db, tg):
    await feed(make.text(1, "/start"), make.press(1, "setup"), make.press(1, "setup:to:4"), make.press(1, "setup:done"))
    assert "الخطوة 1 من 5" in tg.last_view().text and any("تخصص واحد" in (a or "") for a in tg.alerts())
    await feed(make.text(1, "محاسب"))  # typing the job works inside the step
    assert "الخطوة 1 من 5" in tg.last_view().text
    await feed(make.press(1, "t:f58.s7"), make.press(1, "setup:to:2"), make.press(1, "setup:to:2"))
    assert "الخطوة 2 من 5" in tg.last_view().text
    await feed(make.press(1, "setup:to:99"), make.press(1, "setup:edit:6"), make.press(1, "setup:junk"))
    assert (await db.user(1))["setup"] == 2


async def test_setup_left_halfway(feed, make, post, db, sender, tg):
    await feed(make.text(1, "/start"), make.press(1, "setup"), make.press(1, f"t:{R}"), make.press(1, "setup:to:2"),
               make.press(1, "setup:later"))
    assert "كمّل تفعيل" in labels(tg.last_view())
    await post(REACT.format(1))
    await drain(db, sender)
    assert len(jobs(tg, 1)) == 1  # put aside: jobs come
    await feed(make.press(1, "setup"))
    assert "الخطوة 2 من 5" in tg.last_view().text  # goes on from the same step
    await db.pool.execute("UPDATE users SET created_at = now() - interval '2 hours'")
    await post(REACT.format(2))
    await drain(db, sender)
    assert len(jobs(tg, 1)) == 2  # simply left: jobs come after an hour


async def test_work_filter(feed, make, post, db, sender, tg):
    choices = {1: [], 2: ["exp:0"], 3: ["work:part"], 4: ["work:part", "work:strict"], 5: ["work:remote", "work:strict"],
               6: ["exp:2"], 7: ["exp:2", "exp:5"], 8: ["exp:99"], 9: ["exp:0", "exp:2", "exp:any"]}
    for user, keys in choices.items():
        await subscribe(feed, make, user, R)
        await feed(*(make.press(user, k) for k in keys))
    ads = ["خبرة سنتين", "خبرة 3 سنين", "خبرة 7 سنين", "محتاج خبرة", "بدون خبرة", "فول تايم", "بارت تايم", "شغل من البيت", "براتب مجزي"]
    for ad in ads:
        await post(f"مطلوب React Developer\n{ad}\nhr@a.com")
    await drain(db, sender)
    got = {u: {ad for ad in ads if any(f"\n{ad}\n" in t for t in jobs(tg, u))} for u in choices}
    everything = set(ads)
    assert got == {1: everything, 2: everything - {"خبرة سنتين", "خبرة 3 سنين", "خبرة 7 سنين", "محتاج خبرة"}, 3: everything - {"فول تايم"},
                   4: {"بارت تايم"}, 5: {"شغل من البيت"}, 6: everything - {"خبرة 3 سنين", "خبرة 7 سنين", "بدون خبرة"},
                   7: everything - {"خبرة 7 سنين", "بدون خبرة"}, 8: everything - {"خبرة سنتين", "خبرة 3 سنين", "بدون خبرة"},
                   9: everything}
    await feed(make.text(4, "/work"))
    assert "<b>1</b> من 9" in tg.last_view().text and pressed(tg.last_view())["work:strict"].startswith("✅")
    await feed(make.press(4, "latest"))
    await drain(db, sender)
    assert len(jobs(tg, 4)) == 1  # "latest" respects it too
    await feed(make.press(4, "work:part"), make.press(4, "work:strict"), make.press(4, "work:junk"))
    assert (await db.user(4))["work"] == [] and "strict" not in str(pressed(tg.last_view()))


async def test_experience_choices_from_before(db):
    """One upper limit became the choices up to it, so nobody loses jobs in the update."""
    await db.pool.execute("ALTER TABLE users ALTER COLUMN experience DROP DEFAULT, ALTER COLUMN experience DROP NOT NULL")
    await db.pool.execute("ALTER TABLE users ALTER COLUMN experience TYPE smallint USING NULL")
    for user, years in enumerate((None, 0, 2, 5, 99), 1):
        await db.pool.execute("INSERT INTO users (id, experience) VALUES ($1, $2)", user, years)
    await db.pool.execute((Path(database.__file__).parent / "migrations/022_experience_choices.sql").read_text())
    got = [r["experience"] for r in await db.pool.fetch("SELECT experience FROM users ORDER BY id")]
    assert got == [[], [0], [0, 2], [0, 2, 5], [0, 2, 5, 99]]


async def received(feed, make, post, db, sender, *users, ad=REACT.format(1)):
    for user in users:
        await subscribe(feed, make, user, R)
    await post(ad)
    await drain(db, sender)
    return await db.pool.fetchval("SELECT max(id) FROM jobs")


async def test_saved_jobs(feed, make, post, db, sender, tg):
    job = await received(feed, make, post, db, sender, 1)
    await feed(make.press(1, f"job:save:{job}"))
    assert "اتحفظت" in tg.alerts()[-1]
    await feed(make.press(1, "saved"))
    assert f"job:open:{job}" in pressed(tg.last_view())
    await feed(make.press(1, f"job:open:{job}"))
    assert "hr@acme.com" in tg.last_view().text and pressed(tg.last_view())[f"job:save:{job}"] == "✅ محفوظة"
    await feed(make.press(1, f"job:save:{job}"))
    assert await db.saved(1) == []
    await feed(make.text(2, "/start"), make.press(2, f"job:open:{job}"), make.press(2, f"job:save:{job}"))
    assert await db.saved(2) == [] and jobs(tg, 2) == []  # never received it


async def test_applications_are_recorded(feed, make, post, db, sender, tg):
    job = await received(feed, make, post, db, sender, 1)
    assert pressed(tg.last_view())[f"job:apply:{job}"] == "📮 قدّمت"
    await feed(make.text(1, "/applied"))
    assert "لسه مسجلتش" in tg.last_view().text
    await feed(make.press(1, f"job:apply:{job}"))
    assert "تقديماتي" in tg.alerts()[-1]
    edited = tg.calls[-1].reply_markup.inline_keyboard
    assert "✅ قدّمت عليها" in [b.text for row in edited for b in row]
    await feed(make.press(1, f"job:save:{job}"))  # one button must not reset the other
    texts = [b.text for row in tg.calls[-1].reply_markup.inline_keyboard for b in row]
    assert "✅ قدّمت عليها" in texts and "✅ محفوظة" in texts
    await db.pool.execute("UPDATE applications SET applied_at = '2026-03-04 23:30+00'")
    await feed(make.press(1, "applied"))
    assert pressed(tg.last_view())[f"job:open:{job}"].startswith("5/3 • مطلوب React")  # Cairo date
    await db.pool.execute("UPDATE jobs SET status = 'rejected'")  # stays in the record, with a warning
    await feed(make.press(1, "applied"), make.press(1, f"job:open:{job}"))
    assert "اتوقف" in tg.last_view().text
    await feed(make.press(1, f"job:apply:{job}"))
    assert await db.applied(1) == []
    await feed(make.text(2, "/start"), make.press(2, f"job:apply:{job}"))
    assert await db.applied(2) == []  # never received it


async def test_long_application_list_has_pages(feed, make, db, tg):
    await feed(make.text(1, "/start"))
    await db.pool.execute("""INSERT INTO jobs (source_chat_id, source_message_id, body, fingerprint, status, posted_at)
        SELECT 1, n, 'وظيفة ' || n, n, 'published', now() FROM generate_series(1, 20) n""")
    await db.pool.execute("INSERT INTO applications SELECT 1, id FROM jobs")
    shown = set()
    for page in ("applied", "applied:1", "applied:2", "applied:99"):
        await feed(make.press(1, page))
        shown |= {d for d in pressed(tg.last_view()) if d.startswith("job:open")}
    assert len(shown) == 20 and "20 وظيفة" in tg.last_view().text


async def test_reports_hold_an_ad_until_an_admin_decides(feed, make, post, db, sender, tg):
    job = await received(feed, make, post, db, sender, 1, 2, 3, 4)
    await db.toggle_saved(1, job)
    status = lambda: db.pool.fetchval("SELECT status FROM jobs WHERE id = $1", job)
    await feed(make.press(1, f"job:scam:{job}"), make.press(1, f"job:closed:{job}"), make.press(4, f"job:topic:{job}"),
               make.press(2, f"job:scam:{job}"))
    assert await status() == "published"  # one user counts once; "not my field" does not count
    await db.pool.execute("UPDATE deliveries SET status = 'pending' WHERE user_id = 4")
    await feed(make.press(3, f"job:scam:{job}"))
    assert await status() == "review" and "/review" in tg.sent(ADMIN)[-1]
    before = len(jobs(tg, 4))
    await drain(db, sender)
    assert len(jobs(tg, 4)) == before and await db.saved(1) == []  # on hold
    await feed(make.text(ADMIN, "/review"))
    assert "بلّغوا" in tg.last_view().text and "نصب أو بيطلب فلوس: 2" in tg.last_view().text
    await feed(make.press(ADMIN, f"r:ok:{job}"))
    await drain(db, sender)
    assert len(jobs(tg, 4)) == before + 1 and [len(jobs(tg, u)) for u in (1, 2, 3)] == [1, 1, 1]
    await feed(make.press(4, f"job:scam:{job}"))
    assert await status() == "published"  # an admin already cleared it


@pytest.mark.parametrize("night", [True, False])
async def test_quiet_hours(feed, make, post, db, sender, tg, monkeypatch, night):
    monkeypatch.setattr("jobsbot.db.QUIET_NOW", str(night).lower())
    for user in (1, 2):
        await subscribe(feed, make, user, R)
    await feed(make.press(1, "quiet"))
    await post(REACT.format(1))
    await drain(db, sender)
    assert len(jobs(tg, 1)) == (0 if night else 1) and len(jobs(tg, 2)) == 1
    await feed(make.press(1, "latest"))  # asking for jobs beats quiet hours
    await drain(db, sender)
    assert len(jobs(tg, 1)) == 1


async def test_quiet_hours_boundaries(db):
    from jobsbot.db import QUIET_NOW
    for clock, quiet in [("22:59", False), ("23:00", True), ("03:00", True), ("07:59", True), ("08:00", False)]:
        sql = QUIET_NOW.replace("now()", f"(timestamp '2026-07-01 {clock}' AT TIME ZONE 'Africa/Cairo')")
        assert await db.pool.fetchval(f"SELECT {sql}") is quiet, clock


# ---- shared links, broadcasts, checks ----

async def test_shared_job_opens_for_a_new_person(feed, make, post, db, sender, tg):
    job = await received(feed, make, post, db, sender, 1)
    share = [b.url for row in tg.last_view().reply_markup.inline_keyboard for b in row if b.text == "📤 شارك"][0]
    assert share.startswith("https://t.me/share/url?url=https%3A%2F%2Ft.me%2FTestBot%3Fstart%3Djob_") and " " not in share
    await feed(make.text(2, f"/start job_{job}"))
    assert len(jobs(tg, 2)) == 1 and "أهلًا" in tg.last_view().text
    await feed(make.press(2, f"job:save:{job}"))
    assert len(await db.saved(2)) == 1
    await feed(make.press(2, f"t:{R}"), make.press(2, "latest"))
    await drain(db, sender)
    assert len(jobs(tg, 2)) == 1  # not sent a second time
    assert (await db.user(2))["source"] == "share"


async def test_job_goes_out_when_the_bot_name_is_unknown(feed, make, post, db, sender, tg, bot):
    async def broken():
        raise RuntimeError("bad reply")
    object.__setattr__(bot, "me", broken)
    await received(feed, make, post, db, sender, 1)
    assert len(jobs(tg, 1)) == 1 and await statuses(db) == ["sent"]


async def test_shared_link_edge_cases(feed, make, post, db, sender, tg):
    job = await received(feed, make, post, db, sender, 1)
    await db.pool.execute("UPDATE jobs SET published_at = now() - interval '9 days', posted_at = now() - interval '9 days'")
    await subscribe(feed, make, 2, R)
    await feed(make.text(2, "/stop"), make.text(2, f"/start job_{job}"))
    assert "نزل: منذ 9 أيام" in tg.last_view().text and "الإعلان قديم" in tg.last_view().text and (await db.user(2))["state"] == "stopped"
    await db.pool.execute("UPDATE jobs SET status = 'review', review_reason = 'reports'")
    for payload in (job, 999, "9" * 18):
        await feed(make.text(3, f"/start job_{payload}"))
        assert "مش متاحة" in tg.sent(3)[-2] and jobs(tg, 3) == []


async def test_sources_and_demand(feed, make, post, tg):
    await feed(make.text(1, "/start Facebook"), make.text(1, "/start tiktok"), make.text(2, "/start"),
               make.text(3, "/start <b>x"), make.press(1, f"t:{R}"), make.press(2, "t:f58.s7"))
    await post(REACT.format(1))
    await feed(make.text(ADMIN, "/stats"), make.press(ADMIN, "a:growth"))
    text = tg.last_view().text
    assert "facebook: 1" in text and "tiktok" not in text and "دخلوا مباشرة: 2" in text
    assert "برمجة: 1 مشترك، 1 وظيفة" in text and "محاسبة: 1 مشترك، 0 وظيفة" in text


async def test_broadcast_journey(feed, make, db, sender, tg):
    for user in (1, 2, 3):
        await feed(make.text(user, "/start"))
    await feed(make.text(3, "/stop"), make.text(2, "/broadcast", reply_to=77), make.text(ADMIN, "/broadcast"))
    assert await db.pool.fetchval("SELECT count(*) FROM broadcasts") == 0  # not an admin; nothing replied to
    copies = lambda: sorted(c.chat_id for c in tg.calls if isinstance(c, CopyMessage))
    await feed(make.text(ADMIN, "/broadcast", reply_to=77))
    assert copies() == [ADMIN] and "<b>2</b>" in tg.last_view().text
    await drain(db, sender)
    assert copies() == [ADMIN]  # nothing goes out before the confirmation
    await feed(make.press(2, "b:go:1"))
    assert (await db.broadcast(1))["status"] == "draft"
    await feed(make.press(ADMIN, "b:go:1"), make.press(ADMIN, "b:go:1"))
    assert await db.finish_broadcasts() == []
    tg.errors = [TelegramNetworkErrorOnce, forbidden]
    await drain(db, sender)
    assert len(copies()) == 2  # one user got it after a retry, the other blocked the bot
    assert [(b["sent"], b["failed"]) for b in await db.finish_broadcasts()] == [(1, 1)]
    assert await db.finish_broadcasts() == []


async def test_broadcast_stops_and_waits_its_turn(feed, make, post, db, sender, tg, monkeypatch):
    await subscribe(feed, make, 1, R)
    await feed(make.text(ADMIN, "/broadcast", reply_to=77), make.press(ADMIN, "b:go:1"))
    await post(REACT.format(1))
    sender.limiter.next_at = 0
    await sender.step()
    assert len(jobs(tg, 1)) == 1 and (await db.broadcast(1))["sent"] == 0  # the job went first
    monkeypatch.setattr("jobsbot.db.QUIET_NOW", "true")
    await feed(make.press(1, "quiet"))
    await drain(db, sender)
    assert (await db.broadcast(1))["sent"] == 0
    monkeypatch.setattr("jobsbot.db.QUIET_NOW", "false")
    await feed(make.press(ADMIN, "b:stop:1"))
    await drain(db, sender)
    assert (await db.broadcast(1))["sent"] == 0 and "اتوقفت" in tg.last_view().text


async def test_checks_name_the_problem(bot, settings, monkeypatch):
    async def page(session, name, before=None):
        return ('<div data-post="jobs_eg/1"><div class="tgme_widget_message_text">x</div>'
                f'<time datetime="{datetime.now(timezone.utc).isoformat()}"></time></div>')

    class Member:
        status = "administrator"

    async def member(chat, user):
        if chat == "@jobs_eg":
            raise TelegramForbiddenError(None, "bot is not a member")
        return Member
    monkeypatch.setattr("jobsbot.check.fetch_page", page)
    object.__setattr__(bot, "get_chat_member", member)
    results = await run_checks(bot, settings)
    assert [ok for ok, _ in results] == [True, True, True, True, False]
    assert "@jobs_eg" in results[-1][1] and "TestBot" in results[0][1]


async def test_second_program_on_the_token_is_reported_once():
    told = []

    async def tell():
        told.append(1)

    class Busy:
        n = 0

        async def get_updates(self, **k):
            self.n += 1
            if self.n > 3:
                raise TelegramUnauthorizedError(None, "end of test")
            raise TelegramConflictError(None, "terminated by other getUpdates request")
    with pytest.raises(TelegramUnauthorizedError):
        await Poller(Busy(), None, None, retry=0, on_conflict=tell).run()
    assert told == [1]


async def test_choices_move_when_specialties_merge(feed, make, post, db, sender, tg, taxonomy):
    await subscribe(feed, make, 1)
    await db.change_topics(1, lambda _: {"f58.s1", "f58.s7", "f71.s7"})
    await post("مطلوب محاسب\nhr@acme.com")
    await db.pool.execute("UPDATE job_topics SET topic = 'f58.s1'")
    assert await db.apply_merges(taxonomy) == 1
    assert await db.topics(1) == {"f58.s7", "f71.s1"}
    assert await db.job_topics(1) == {"f58.s7"}
    assert await db.apply_merges(taxonomy) == 0  # safe on every start
    assert (await import_state({"subscribers": {"7": {"active": True, "subs": [
        {"field": "f58", "specs": ["f58s1", "f58s4"]}]}}}, db, taxonomy)) == ["7: 2 choices"]
    assert await db.topics(7) == {"f58.s7", "f58.s8"}


# ---- public page ----

def page(*posts):
    return "".join(
        f'''<div class="tgme_widget_message js-widget_message" data-post="Jobs_EG/{i}">
        <div class="tgme_widget_message_text js-message_reply_text">quoted</div>
        <div class="tgme_widget_message_text js-message_text" dir="auto">{text}<br/><div>x &amp; y</div>
        <a href="https://x.com/{i}">hr@acme.com</a></div>
        <time datetime="{(datetime.now(timezone.utc) - age).isoformat()}" class="time">1</time></div>'''
        for i, text, age in posts)


async def test_public_page_reader(feed, make, bot, db, settings, taxonomy, monkeypatch):
    await subscribe(feed, make, 1, R)
    reader = WebReader(bot, db, settings, taxonomy, None)
    reader.pause = 0
    hour, day = timedelta(hours=1), timedelta(days=1)
    pages = {None: [(8, "React Developer 8", hour)], 8: [(7, "React Developer 7", 2 * day), (6, "كلام", 2 * day)],
             6: [(5, "React Developer 5", 30 * day)]}
    asked = []

    async def fetch(session, name, before):
        asked.append(before)
        return page(*pages.get(before, []))
    monkeypatch.setattr(reader, "fetch", fetch)

    await reader.read("jobs_eg", -5)
    assert asked == [None, 8, 6] and await db.cursor(-5) == 8
    assert await statuses(db) == []  # the first read only fills /latest
    rows = await db.pool.fetch("SELECT source_message_id, status, body FROM jobs ORDER BY 1")
    assert [(r[0], r[1]) for r in rows] == [(6, "archived"), (7, "published"), (8, "published")]
    assert "x & y" in rows[1]["body"] and "quoted" not in rows[1]["body"]

    # Post 10 also arrived as a live update; 9 was published by the bot itself, so it did not.
    live = make.post("React Developer 10 hr@acme.com", chat_id=-5, username="Jobs_EG").channel_post
    await ingest_channel_post(live.model_copy(update={"message_id": 10}), db, settings, taxonomy)
    pages[None] = [(9, "React Developer 9", hour), (10, "React Developer 10", hour)]
    pages[9] = [(8, "React Developer 8", hour)]
    await reader.read("jobs_eg", -5)
    await reader.read("jobs_eg", -5)
    assert await db.pool.fetchval("SELECT count(*) FROM deliveries") == 2 and await db.cursor(-5) == 10

    pages[None] = [(11, "React Developer 11", hour)]
    monkeypatch.setattr(db, "add_job", None)
    with pytest.raises(TypeError):
        await reader.read("jobs_eg", -5)
    assert await db.cursor(-5) == 10  # a failed read is repeated


@pytest.fixture
def inviter(bot, db, settings, sender, monkeypatch):
    monkeypatch.setattr(database, "INVITE_HOURS", (0, 24))  # whatever the hour of the test
    sender.limiter.interval = 0
    return Inviter(bot, db, settings, sender.limiter, None)


def cards(tg, user):
    return [c for c in tg.calls if isinstance(c, SendMessage) and c.chat_id == user and c.reply_markup
            and any(b.callback_data == "joined" for row in c.reply_markup.inline_keyboard for b in row)]


async def later(db, hours):
    await db.pool.execute(
        "UPDATE users SET checked_at = checked_at - $1::interval, invited_at = invited_at - $1::interval", timedelta(hours=hours))


async def test_card_repeats_until_the_user_joins(feed, make, db, tg, inviter):
    for user in (1, 2, 3, 4):
        await subscribe(feed, make, user, R)
    await feed(make.text(3, "/stop"), make.text(5, "/start"))  # 5 is still in the guided setup
    tg.members = {2}
    await inviter.step()
    await inviter.step()
    assert [len(cards(tg, u)) for u in (1, 2, 3, 4, 5)] == [1, 0, 0, 1, 0]
    assert "t.me/jobs_eg" in cards(tg, 1)[0].text
    await later(db, 7)
    await inviter.step()
    assert len(cards(tg, 1)) == 1  # three a day: every 8 hours of this 24-hour window
    await later(db, 1.1)
    await inviter.step()
    assert len(cards(tg, 1)) == 2 and cards(tg, 1)[0].text != cards(tg, 1)[1].text
    assert [c.chat_id for c in tg.calls if isinstance(c, DeleteMessage)] == [1, 4]

    await feed(make.press(1, "joined"))
    assert "لسه مش لاقيك" in tg.alerts()[-1]
    tg.members = {1, 2, 4}
    await feed(make.press(1, "joined"))
    assert "نورت القناة" in tg.last_view().text
    await later(db, 13)
    await inviter.step()
    assert len(cards(tg, 1)) == 2 and len(cards(tg, 4)) == 2
    assert [c.chat_id for c in tg.calls if isinstance(c, DeleteMessage)] == [1, 4, 4]  # 4 joined by himself; the thanks of 1 stay
    tg.members = {2}  # left the channel: invited again
    await later(db, 13)
    await inviter.step()
    await later(db, 0.2)
    await inviter.step()
    assert len(cards(tg, 1)) == 3


async def test_card_waits_for_the_day_and_obeys_the_admin(feed, make, db, tg, inviter, monkeypatch):
    await subscribe(feed, make, 1, R)
    monkeypatch.setattr(database, "INVITE_HOURS", (24, 36))  # never now
    await inviter.step()
    assert not cards(tg, 1)
    monkeypatch.setattr(database, "INVITE_HOURS", (0, 24))
    await feed(make.press(ADMIN, "a:invites:0"))
    await later(db, 1)
    await inviter.step()
    assert not cards(tg, 1) and "متوقف" in tg.last_view().text
    await feed(make.press(1, "a:invites:6"))  # not an admin
    await inviter.step()
    assert not cards(tg, 1)
    await feed(make.press(ADMIN, "a:invites:6"))
    await inviter.step()
    assert len(cards(tg, 1)) == 1


async def test_card_when_telegram_refuses(feed, make, db, tg, inviter):
    await subscribe(feed, make, 1, R)
    await subscribe(feed, make, 2, R)
    tg.member_error = lambda m: TelegramBadRequest(m, "Bad Request: member list is inaccessible")
    with pytest.raises(CannotCheck):
        await inviter.step()
    assert not cards(tg, 1)  # never a card to someone who may be a member
    tg.member_error = lambda m: TelegramBadRequest(m, "Bad Request: PARTICIPANT_ID_INVALID")
    tg.errors = [forbidden]
    await inviter.step()
    assert await db.pool.fetchval("SELECT state FROM users WHERE id = 1") == "blocked" and len(cards(tg, 2)) == 1


async def test_admin_sees_the_subscribers(feed, make, db, tg, inviter):
    for user in range(1, 13):
        await subscribe(feed, make, user, R)
    tg.members = {1}
    await feed(make.text(12, "/stop"))
    await db.set_name(2, "<b>منى & علي", "mona_1")
    await db.pool.execute("UPDATE users SET name = NULL WHERE id = 3")
    await feed(make.press(ADMIN, "a:users:all:0"))
    view = tg.last_view()
    assert ": 11 (صفحة 1 من 2)" in view.text.replace("</b>", "") and "a:users:all:1" in pressed(view)
    await feed(make.press(ADMIN, "a:users:all:9"))  # a page that is gone
    assert "صفحة 2 من 2" in tg.last_view().text
    await feed(make.text(ADMIN, "/users @mona"))
    view = tg.last_view().text
    assert "&lt;b&gt;منى &amp; علي" in view and "@mona_1" in view and "برمجة" in view
    await inviter.step()
    assert await db.pool.fetchval("SELECT name FROM users WHERE id = 3") == "عضو 3"  # filled for old subscribers
    await feed(make.press(ADMIN, "a:users:in:0"))
    assert "</b>: 1\n" in tg.last_view().text and "عضو 1<" in tg.last_view().text
    await feed(make.press(ADMIN, "a:users:gone:0"))
    assert "موقّف الوظايف" in tg.last_view().text
    before = len(tg.sent())
    await feed(make.press(1, "a:users:all:0"), make.text(1, "/users"))
    assert not any("tg://user" in t for t in tg.sent()[before:])
    await feed(make.press(1, "set"))
    assert "a:stats" not in pressed(tg.last_view())
    await feed(make.press(ADMIN, "set"))
    assert "a:home" in pressed(tg.last_view()) and "gen" not in pressed(tg.last_view())


async def test_a_link_for_each_group(feed, make, db, tg):
    await feed(make.press(ADMIN, "a:new:link"), make.text(ADMIN, " وظائف  القاهرة <1> "))
    assert "t.me/TestBot?start=01<" in tg.last_view().text and "وظائف القاهرة &lt;1&gt;" in tg.last_view().text
    copy = [b.copy_text.text for row in tg.last_view().reply_markup.inline_keyboard for b in row if b.copy_text]
    assert copy == ["https://t.me/TestBot?start=01"]
    await feed(make.text(ADMIN, "/link وظائف القاهرة <1>"), make.text(ADMIN, "/link شغل اسكندرية"))
    assert len(await db.links()) == 2  # the same name gives the same link

    await feed(make.text(7, "/start"))  # already a subscriber before pressing the link
    await feed(make.text(1, "/start 01"), make.text(2, "/start 1"), make.text(1, "/start 01"), make.text(1, "/start 01"),
               make.text(7, "/start 01"), make.text(3, "/start"))
    await feed(make.press(1, "setup:later"), make.press(1, f"t:{R}"), make.text(2, "/stop"))
    best = (await db.links(best_first=True))[0]
    assert (best["code"], best["joined"], best["today"], best["active"], best["chose"], best["starts"]) == ("01", 2, 2, 1, 1, 5)
    await feed(make.press(ADMIN, "a:users:all:0"))
    assert tg.last_view().text.count("جه من: وظائف القاهرة &lt;1&gt;") == 1
    await feed(make.press(ADMIN, "a:growth"))
    assert "وظائف القاهرة &lt;1&gt;: 2" in tg.last_view().text

    await feed(make.press(1, "a:unlink:1"), make.text(1, "/link x"))  # not an admin
    assert len(await db.links()) == 2
    await feed(make.press(ADMIN, "a:unlink:1"))
    assert "القاهرة" not in tg.last_view().text and "شغل اسكندرية" in tg.last_view().text
    await feed(make.press(ADMIN, "a:link:1"), make.press(ADMIN, "a:users:all:0"))
    assert "جه من: وظائف القاهرة" in tg.last_view().text  # his origin is still known


async def test_facebook_groups_use_their_own_id(feed, make, db, tg):
    assert len(GROUPS) == len({code for _, code in GROUPS}) == 65
    await feed(make.text(1, "/start 371828284953604"))  # posted before the bot knew the group
    await db.seed_links(GROUPS)
    await feed(make.press(ADMIN, "a:links:0"))
    assert "<b>01</b> • شغل ٦ اكتوبر: <b>1</b>" in tg.last_view().text and "صفحة 1 من 7" in tg.last_view().text
    first = (await db.links())[0]["id"]
    await feed(make.press(ADMIN, f"a:link:{first}"))
    assert "?start=01<" in tg.last_view().text
    await feed(make.press(ADMIN, f"a:unlink:{first}"))
    await db.seed_links(GROUPS)  # a restart does not bring back what was removed
    assert len(await db.links()) == 64
    await feed(make.text(ADMIN, "/link 66. جروب جديد ✅ - https://www.facebook.com/groups/77/?ref=share\nتاني - facebook.com/groups/My.Jobs/"))
    assert "اتسجل 2 جروب" in tg.last_view().text
    names = await db.link_names()
    assert names["66"] == "جروب جديد" and names["67"] == "تاني"
    await feed(make.text(2, "/start 77"), make.text(3, "/start 65"), make.text(4, "/start 1883216605181156"),
               make.text(5, "/start facebook"))
    rows = await db.pool.fetch("SELECT id, source FROM users WHERE id < 10 ORDER BY id")
    assert [tuple(r) for r in rows] == [(1, "01"), (2, "66"), (3, "65"), (4, "65"), (5, "facebook")]
    await feed(make.press(ADMIN, "a:top:0"))
    assert tg.last_view().text.split("\n")[2].startswith("<b>65</b>") and "a:top:1" in pressed(tg.last_view())


async def test_summary_of_today(feed, make, post, db, sender, tg):
    await subscribe(feed, make, 1)
    await feed(make.press(1, "w:f58"), make.press(1, "w:f59"), make.press(1, "home"))
    assert "today" in pressed(tg.last_view())
    await post("محاسب عام — 9,000 جنيه\n\nمدينة نصر\n\n📞 01012345678")
    await post("محاسب <تكاليف>\n\nطنطا\n\n📞 01012345679")
    await post("محامي عقود\n\n📞 01012345670")
    await post("محاسب أمس\n\n📞 01012345671")
    await db.pool.execute("UPDATE jobs SET posted_at = posted_at - interval '1 day' WHERE id = 4")
    await feed(make.press(1, "today"))
    assert pressed(tg.last_view())["today:f58:0"] == "محاسبة (2)" and pressed(tg.last_view())["today:f59:0"] == "محاماة (1)"
    await feed(make.press(1, "today:f58:0"))
    text = tg.last_view().text
    assert "محاسبة" in text and "محاسب عام\n📍 مدينة نصر • 💰 9,000 جنيه" in text and "&lt;تكاليف&gt;" in text
    assert "محامي" not in text and "أمس" not in text
    await feed(make.press(1, "day:1"))
    assert "رابط التقديم" in tg.last_view().text and "job:save:1" in pressed(tg.last_view())
    await drain(db, sender)
    assert sum("محاسب عام" in t and "رابط التقديم" in t for t in tg.sent(1)) == 1  # opened, so not sent again
    await feed(make.press(1, "pl:gharbia"), make.press(1, "today:f58:9"))
    assert "محاسب عام" not in tg.last_view().text and "تكاليف" in tg.last_view().text

    await subscribe(feed, make, 2)
    await feed(make.text(2, "/today"))
    assert "اختار تخصصك" in tg.last_view().text
    await feed(make.press(2, "w:f59"), make.text(2, "/today"))
    assert "محامي عقود" in tg.last_view().text  # one domain opens at once
    await feed(make.press(2, "x:f59:0"), make.press(2, "w:f49"), make.press(2, "today:f58:0"))
    assert "لسه مفيش وظايف" in tg.last_view().text  # an old button of a domain that was removed


async def test_long_summary_has_pages(feed, make, post, db, tg):
    await subscribe(feed, make, 1)
    await feed(make.press(1, "w:f58"))
    for i in range(12):
        await post(f"محاسب رقم {i}\n\n📞 010123456{i:02d}")
    await feed(make.press(1, "today"))
    assert "صفحة 1 من 2" in tg.last_view().text and "today:f58:1" in pressed(tg.last_view())
    await feed(make.press(1, "today:f58:1"))
    assert "<b>12.</b> محاسب رقم 0" in tg.last_view().text and "today:f58:0" in pressed(tg.last_view())


async def test_cv_feature_is_announced(feed, make, db, sender, tg):
    for user in (1, 2, 3):
        await subscribe(feed, make, user, R)
    await feed(make.press(1, "home"), make.press(1, "cv"))
    assert "قريبًا" in tg.last_view().text and "cv:yes" in pressed(tg.last_view())
    await feed(make.press(1, "cv:yes"), make.press(1, "cv:yes"))
    assert await db.cv_asked() == (1, 1)
    await feed(make.press(1, "applied"))
    assert "cv" in pressed(tg.last_view())
    await feed(make.press(2, "a:cvsend"))  # not an admin
    assert await db.pool.fetchval("SELECT count(*) FROM broadcasts") == 0
    await feed(make.press(ADMIN, "a:cv"), make.press(ADMIN, "a:cvsend"))
    await db.pool.execute("DELETE FROM users WHERE id = $1", ADMIN)
    source = tg.n - 1
    assert isinstance(tg.calls[-2], SendPhoto) and len(tg.calls[-2].caption) < 1024
    assert "لـ <b>" in tg.last_view().text and not [c for c in tg.calls if isinstance(c, CopyMessage)]
    await feed(make.press(ADMIN, "b:go:1"))
    await db.pool.execute("UPDATE broadcast_deliveries SET status = 'cancelled' WHERE user_id = $1", ADMIN)
    await drain(db, sender)
    copies = [c for c in tg.calls if isinstance(c, CopyMessage)]
    assert sorted(c.chat_id for c in copies) == [2, 3]  # 1 asked already
    assert all(c.message_id == source and "cv:yes:card" in pressed(c) for c in copies)
    await feed(make.press(2, "cv:yes:card"))
    assert await db.cv_asked() == (2, 2)


async def test_cv_ad_link_and_channel_post(feed, make, db, tg, settings, taxonomy):
    await db.seed_links(GROUPS)
    await feed(make.text(1, "/start cv"), make.text(2, "/start cv-01"), make.text(3, "/start cv-02 "))
    posters = [c for c in tg.calls if isinstance(c, SendPhoto)]
    assert [c.chat_id for c in posters] == [1, 2, 3] and all("cv:yes" in pressed(c) for c in posters)
    rows = await db.pool.fetch("SELECT source FROM users ORDER BY id")
    assert [r["source"] for r in rows] == ["cv", "01", "02"]
    await feed(make.press(1, "home"))
    assert "إحنا نقدّملك" not in tg.last_view().text  # a new user first chooses a profession

    await feed(make.press(1, "a:cvpost:go"), make.press(ADMIN, "a:cvpost"))
    posters = [c for c in tg.calls if isinstance(c, SendPhoto)][3:]
    assert [c.chat_id for c in posters] == [ADMIN]  # a preview only
    await feed(make.press(ADMIN, "a:cvpost:go"))
    post = [c for c in tg.calls if isinstance(c, SendPhoto)][-1]
    assert post.chat_id == "@jobs_eg" and "https://t.me/jobs_eg/" in tg.last_view().text
    assert post.reply_markup.inline_keyboard[0][0].url.endswith("?start=cv")
    # Read back from the channel's page, it is not taken for a job.
    text = re.sub("<[^>]+>", "", post.caption)
    await ingest_channel_post(make.post(text, chat_id=-5, username="jobs_eg").channel_post, db, settings, taxonomy)
    assert await db.pool.fetchval("SELECT count(*) FROM jobs") == 0


async def test_an_admin_is_no_subscriber(feed, make, post, db, sender, tg, inviter):
    await db.set_admins(())
    await subscribe(feed, make, ADMIN, R)  # was a subscriber before
    await subscribe(feed, make, 1, R)
    await post(REACT.format(1))
    await db.set_admins({ADMIN})
    await feed(make.text(ADMIN, "/start"), make.press(ADMIN, "resume"), make.press(ADMIN, "home"), make.press(ADMIN, "a:follow"))
    assert "لوحة الأدمن" in tg.last_view().text
    await post(REACT.format(2))
    await drain(db, sender)
    await inviter.step()
    assert len(jobs(tg, 1)) == 2 and not jobs(tg, ADMIN) and not cards(tg, ADMIN) and len(cards(tg, 1)) == 1
    s = await db.stats()
    assert (s["active"], s["joined"], s["stopped"], s["blocked"]) == (1, 1, 0, 0)
    assert (await db.people("all", 0, 10))[0] == 1 and (await db.people("all", 0, 10, str(ADMIN)))[0] == 0
    assert sum(r["users"] for r in await db.demand()) == sum(r["users"] for r in await db.sources()) == 1
    await db.deactivate(ADMIN, "blocked")
    assert (await db.user(ADMIN))["state"] == "admin"
    await db.set_admins({5})  # not an admin any more: nothing arrives before they press Start
    assert (await db.user(ADMIN))["state"] == "stopped" and (await db.user(5))["state"] == "admin"


async def test_admin_does_everything_with_buttons(feed, make, db, tg):
    await subscribe(feed, make, 1, R)
    await db.set_name(1, "منى", None)
    await feed(make.text(ADMIN, "أهلًا"))
    assert "مفيش حاجة مستنياك" in tg.last_view().text
    await feed(make.press(ADMIN, "a:new:post"), make.text(ADMIN, REACT.format(1)))
    assert "اتنشر" in tg.sent(ADMIN)[-1] and "a:m:jobs" in pressed(tg.last_view())
    await feed(make.press(ADMIN, "a:new:find"), make.text(ADMIN, "منى"))
    assert "منى" in tg.last_view().text and "a:m:users" in pressed(tg.last_view())
    await feed(make.press(ADMIN, "a:new:cast"), make.text(ADMIN, "كل سنة وانتم طيبين"))
    assert "b:go:1" in pressed(tg.last_view()) and [c.chat_id for c in tg.calls if isinstance(c, CopyMessage)] == [ADMIN]
    await feed(make.press(ADMIN, "a:new:cast"), make.press(ADMIN, "a:m:ads"), make.text(ADMIN, "مش رسالة للناس"))  # cancelled
    assert await db.pool.fetchval("SELECT count(*) FROM broadcasts") == 1 and "لوحة الأدمن" in tg.last_view().text
    before = len(tg.sent(1))
    await feed(make.press(1, "a:home"), make.press(1, "a:new:cast"), make.text(1, "رسالة للكل"))  # not an admin
    assert await db.pool.fetchval("SELECT count(*) FROM broadcasts") == 1
    assert not any("لوحة الأدمن" in x for x in tg.sent(1)[before:])


async def test_no_dead_end_in_the_admin_panel(feed, make, post, db, tg, monkeypatch):
    async def fine(bot, settings):
        return [(True, "تمام")]
    monkeypatch.setattr("jobsbot.admin.run_checks", fine)
    await subscribe(feed, make, 1, R)
    await db.seed_links(GROUPS)
    await post("شغل كويس جدا\nhr@acme.com")
    await db.send_topup(await db.open_topup(1, "wallet", 99), "01012345678")
    await db.pool.execute("""INSERT INTO cv_orders (user_id, price, data) VALUES (1, 99, '{"lang": "ar", "name": "منى", "phone": "01012345678"}')""")
    await feed(make.text(ADMIN, "/start"))
    top = pressed(tg.last_view())
    assert {"a:t:next", "a:o", "a:review"} <= set(top) and len(tg.last_view().reply_markup.inline_keyboard) == 7
    seen, queue = set(), list(top)
    shape = lambda d: re.sub(r"\d+$|(?<=r:dom:1:).*|(?<=r:set:1:).*|(?<=r:sec:1:).*", "", d)  # one of each kind
    while queue:
        data = queue.pop(0)
        if shape(data) in seen:
            continue
        seen.add(shape(data))
        n = len(tg.calls)
        await feed(make.press(ADMIN, data))
        views = [c for c in tg.calls[n:] if getattr(c, "reply_markup", None) and getattr(c, "chat_id", 0) == ADMIN]
        for view in views:
            found = pressed(view)
            queue += [d for d in found if d.startswith(("a:", "r:", "b:"))]  # not those of a preview
        if views and data != "a:sample" and not data.startswith("a:cv"):
            assert any(d.startswith(("a:", "r:", "b:")) for d in found), data
            leads = {"a:home", "a:pay", "a:cv"} | {f"a:m:{s}" for s in ("jobs", "users", "ads")}
            assert leads & set(found) or any(x in str(found) for x in ("رجوع", "لا", "إلغاء", "رفض")), (data, found)
    assert {"a:check", "a:growth", "a:invite", "a:cv", "a:pay", "a:stats", "a:new:link"} <= seen


async def test_send_all_jobs_of_the_summary(feed, make, post, db, sender, tg):
    await subscribe(feed, make, 1)
    await feed(make.press(1, "w:f58"), make.press(1, "w:f59"))
    for i in range(12):
        await post(f"محاسب رقم {i}\n\n📞 010123456{i:02d}")
    await post("محامي عقود\n\n📞 01012345670")
    await drain(db, sender)  # all of them were received before
    await feed(make.press(1, "today:f58:1"))
    assert pressed(tg.last_view())["dayall:f58"] == "📬 ابعتلي الكل (12)"
    before = len(tg.sent(1))
    await feed(make.press(1, "dayall:f58"), make.press(1, "dayall:f58"))  # a double tap sends once
    assert "في الطريق" in tg.alerts()[-1]
    for _ in range(12):
        await db.pool.execute("UPDATE users SET next_send_at = now()")
        sender.limiter.next_at = 0
        assert await sender.step()
    got = tg.sent(1)[before:]
    assert [re.search(r"محاسب رقم (\d+)", t)[1] for t in got] == [str(i) for i in range(11, -1, -1)]
    await feed(make.text(1, "/stop"), make.press(1, "dayall:f58"))
    assert "متوقفة" in tg.alerts()[-1]
    assert not await db.pool.fetchval("SELECT count(*) FROM deliveries WHERE status = 'pending'")


async def test_direction_is_set_on_what_is_sent(bot, tg, taxonomy):
    bot.session.middleware(right_to_left_messages)
    await bot.send_message(1, "💼 Telesales بنات\nOffice Manager")
    assert tg.calls[-1].text == f"{RLM}💼 Telesales بنات\nOffice Manager"
    await cv.send_poster(bot, 1, "HR مسؤول", cv.buttons(False, "b"))
    assert tg.calls[-1].caption == f"{RLM}HR مسؤول"
    assert not re.search("[A-Za-z]", re.sub("<[^>]+>", "", cv.TEXT + cv.CHANNEL_TEXT))
