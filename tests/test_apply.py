"""«قدّملي»: details once, consent, one request per job, and what the admin does with it."""
import pytest
from aiogram.methods import CopyMessage, SendDocument

from jobsbot import apply
from jobsbot.ingest import ingest_channel_post
from jobsbot.sender import Sender

from .conftest import ADMIN
from .test_cv import pressed

JOB = "💼 محاسب تكاليف {}\n🏢 شركة النور\n📍 القاهرة\n📞 0101234000{}"


@pytest.fixture
def post(db, settings, taxonomy, make):
    async def run(text):
        await ingest_channel_post(make.post(text).channel_post, db, settings, taxonomy)
        return await db.pool.fetchval("SELECT max(id) FROM jobs")
    return run


async def trial(user, tg, say, tap):
    await tap(ADMIN, "a:ap:link")
    code = tg.last_view().text.split("start=")[1].split("<")[0]
    await say(user, f"/start {code}")
    return code


async def fill(user, feed, make, say, tap):
    await tap(user, "ap:go")
    await feed(make.file(user, "cv.pdf"))
    await say(user, "منى أحمد السيد")
    await tap(user, "ap:set:gender:f")
    await say(user, "01055555555", "عندي 5 سنين خبرة <SAP>.")
    await tap(user, "ap:keep:leave")
    await say(user, "12000 جنيه", "10000 جنيه", "بعد أسبوعين", "مدينة نصر", "الأحد بعد 1")
    await tap(user, "ap:set:place:both")


async def test_closed_until_a_trial_link_is_opened(feed, make, post, db, bot, taxonomy, tg, say, tap):
    job = await post(JOB.format(1, 1))
    await say(1, "/start"), await say(2, "/start")
    await tap(1, "ap", f"ap:job:{job}")
    assert "لسه مش مفتوحة" in tg.alerts()[-1] and not await db.apply_requests(1)
    code = await trial(1, tg, say, tap)
    assert "الميزة اشتغلت" in tg.sent(1)[-1] and "tg://user?id=1" in tg.sent(ADMIN)[-1]
    await say(2, f"/start {code}")  # once only
    assert "اتستخدم" in tg.sent(2)[-1] and await db.can_apply(1) and not await db.can_apply(2)
    # the button is under the jobs of the tester alone
    for user in (1, 2):
        await tap(user, "setup:later", "t:f64")
    await db.pool.execute("INSERT INTO deliveries (user_id, job_id) VALUES (1, $1), (2, $1) ON CONFLICT DO NOTHING", job)
    sender = Sender(bot, db, taxonomy, rate=1000)
    n = len(tg.calls)
    while await sender.step():
        pass
    cards = {c.chat_id: pressed(c) for c in tg.calls[n:]}
    assert f"ap:job:{job}" in cards[1] and f"ap:job:{job}" not in cards[2]
    await tap(1, f"job:report:{job}", f"job:back:{job}")
    assert f"ap:job:{job}" in {b.callback_data for r in tg.calls[-1].reply_markup.inline_keyboard for b in r}
    # others press nothing of the admin's
    await tap(2, "a:ap:open!", "a:ap:link")
    assert not await db.can_apply(2)
    await tap(ADMIN, "a:ap:open")
    assert not await db.can_apply(2)  # asks first
    await tap(ADMIN, "a:ap:open!")
    assert await db.can_apply(2)
    await tap(ADMIN, "a:ap:close", "a:ap:clear")
    assert not await db.can_apply(1) and not await db.can_apply(2)


async def test_from_details_to_the_interview(feed, make, post, db, tg, say, tap):
    job = await post(JOB.format(1, 1))
    await say(1, "/start")
    await trial(1, tg, say, tap)
    await feed(make.press(1, "ap:go"), make.photo(1))
    assert "PDF أو Word" in tg.last_view().text
    await fill(1, feed, make, say, tap)
    assert "AI" in tg.last_view().text and "ap:agree" in pressed(tg.last_view())
    await tap(1, f"ap:job:{job}")  # nothing goes out before the consent
    assert "محتاجين بياناتك" in tg.last_view().text
    await tap(1, "ap:agree", "ap:jobs")
    assert f"ap:job:{job}" in pressed(tg.last_view())
    await tap(1, f"ap:job:{job}")
    text = tg.last_view().text
    assert "حابة أقدّم" in text and "محاسب تكاليف 1" in text and "&lt;SAP&gt;" in text and "10000" not in text
    assert (await db.open_requests()) == []
    r = (await db.pool.fetchval("SELECT id FROM apply_requests"))
    await tap(1, f"ap:text:{r}")
    await say(1, "السلام عليكم، أنا منى وبقدّم على الوظيفة.")
    await tap(1, f"ap:send:{r}", f"ap:send:{r}")  # a double tap
    assert sum("طلب تقديم جديد" in t for t in tg.sent(ADMIN)) == 1
    await tap(2, f"ap:my:{r}", f"ap:cancel:{r}")  # someone else's
    assert (await db.apply_request(r))["status"] == "new"

    await tap(ADMIN, "a:home")
    assert "طلبات تقديم جديدة (1)" in str(tg.last_view().reply_markup)
    await tap(ADMIN, "a:ap", f"a:ap:card:{r}")
    url = next(b.url for row in tg.last_view().reply_markup.inline_keyboard for b in row if b.url)
    assert url.startswith("https://wa.me/201012340001?text=")
    await tap(ADMIN, f"a:ap:kit:{r}")
    kit = tg.sent(ADMIN)[-1]
    assert [c.document for c in tg.calls if isinstance(c, SendDocument)] == ["file-cv.pdf"]
    assert all(x in kit for x in ("أقل مرتب تقبله: 10000", "الأحد بعد 1", "أنا منى وبقدّم", "wa.me/201012340001", "النوع: ست"))
    await tap(ADMIN, f"a:ap:meet:{r}")  # not sent yet
    assert await db.waiting(ADMIN) is None
    await tap(ADMIN, f"a:ap:sent:{r}")
    assert "اتبعت للشركة" in tg.sent(1)[-1] and len(await db.applied(1)) == 1
    await tap(1, f"ap:cancel:{r}")
    assert "مينفعش يتلغى" in tg.alerts()[-1]
    # a question and its answer
    await tap(ADMIN, f"a:ap:ask:{r}")
    await say(ADMIN, "معاك رخصة؟")
    assert "معاك رخصة؟" in tg.sent(1)[-1]
    await tap(1, f"ap:reply:{r}")
    await say(1, "أيوه")
    assert [c.chat_id for c in tg.calls if isinstance(c, CopyMessage)] == [ADMIN]
    # the interview, also after the feature is closed again
    await tap(ADMIN, "a:ap:clear", f"a:ap:meet:{r}")
    await say(ADMIN, "الأحد 2 الظهر\nمدينة نصر")
    assert "ap:yes:1" in pressed([c for c in tg.calls if getattr(c, "chat_id", 0) == 1 and hasattr(c, "text")][-1])
    await tap(1, f"ap:yes:{r}")
    assert "هيحضر" in tg.sent(ADMIN)[-1] and (await db.apply_request(r))["coming"] is True
    await tap(1, f"ap:no:{r}")
    await say(1, "ينفع الخميس؟")
    assert (await db.apply_request(r))["coming"] is False and len([c for c in tg.calls if isinstance(c, CopyMessage)]) == 2
    await tap(ADMIN, f"a:ap:rejected:{r}", f"a:ap:rejected:{r}")
    done = await db.apply_request(r)
    assert done["status"] == "rejected" and done["data"] == {} and sum("اعتذرت" in t for t in tg.sent(1)) == 1


async def test_limits_same_company_and_wiping(feed, make, post, db, tg, say, tap):
    ids = [await post(JOB.format(n, n)) for n in range(1, 8)]
    await db.set_option("apply_open", 1)
    for user in (1, 2):
        await say(user, "/start")
        await fill(user, feed, make, say, tap)
        await tap(user, "ap:agree")
    for job in ids[:apply.PER_DAY + 1]:
        await tap(1, f"ap:job:{job}")
        await tap(1, f"ap:send:{await db.pool.fetchval('SELECT max(id) FROM apply_requests')}")
    assert "كمّل بكرة" in tg.alerts()[-1] and len(await db.open_requests()) == apply.PER_DAY
    await tap(2, f"ap:job:{ids[0]}")
    last = await db.pool.fetchval("SELECT max(id) FROM apply_requests")
    await tap(2, f"ap:send:{last}")
    await tap(ADMIN, f"a:ap:card:{last}")
    assert "لنفس الشركة" in tg.last_view().text
    # cancelled by the user, asked again
    await tap(2, f"ap:cancel:{last}")
    assert "متبعتوش" in tg.sent(ADMIN)[-1] and (await db.apply_request(last))["data"] == {}
    await tap(2, f"ap:job:{ids[0]}", f"ap:send:{last}")
    assert (await db.apply_request(last))["status"] == "new"
    await tap(1, "ap:me", "ap:wipe")
    assert await db.apply_profile(1)
    await tap(1, "ap:wipe!")
    assert await db.apply_profile(1) is None
    assert {r["status"] for r in await db.pool.fetch("SELECT status FROM apply_requests WHERE user_id = 1")} == {"cancelled"}
    assert not await db.pool.fetchval("SELECT count(*) FROM apply_requests WHERE user_id = 1 AND data <> '{}'")
    await db.delete_user(2)
    assert not await db.pool.fetchval("SELECT count(*) FROM apply_requests WHERE user_id = 2")


async def test_an_admin_can_test_and_reuse_the_written_cv(feed, make, post, db, tg, say, tap):
    job = await post(JOB.format(1, 1))
    await trial(ADMIN, tg, say, tap)
    await db.pool.execute("""INSERT INTO cv_orders (user_id, price, status, data, files) VALUES ($1, 99, 'done',
        '{"lang": "ar", "name": "منى أحمد", "phone": "01055555555", "city": "الجيزة"}', '[{"kind": "document", "id": "x", "name": "cv.pdf"}]')""", ADMIN)
    await tap(ADMIN, "ap:go", "ap:mycv")
    assert "منى أحمد" in tg.last_view().text
    await tap(ADMIN, "ap:keep:name", "ap:set:gender:m", "ap:keep:phone")
    await say(ADMIN, "محاسب من 5 سنين")
    await tap(ADMIN, "ap:keep:leave")
    await say(ADMIN, "12000")
    await tap(ADMIN, "ap:keep:least")
    await say(ADMIN, "فورًا")
    await tap(ADMIN, "ap:keep:city")
    await say(ADMIN, "أي يوم")
    await tap(ADMIN, "ap:set:place:online", "ap:agree", "ap:jobs", f"ap:job:{job}")
    assert "حابب أقدّم" in tg.last_view().text
    # an edit goes back to the details, not through all the questions
    await tap(ADMIN, "ap:q:wanted")
    await say(ADMIN, "15000")
    assert "بياناتك للتقديم" in tg.last_view().text and "15000" in tg.last_view().text
    assert (await db.user(ADMIN))["state"] == "admin"


def test_only_ads_with_whatsapp_or_an_email():
    assert apply.reach(["19999", "01012345678", "a@b.com"]) == "https://wa.me/201012345678"
    assert apply.reach(["https://forms.gle/x", "hr@acme.com"]) == "hr@acme.com"
    assert apply.reach(["19999", "@someone", "https://forms.gle/x"]) is None
