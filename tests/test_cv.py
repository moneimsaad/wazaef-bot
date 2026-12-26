"""The CV orders, the wallet and both ways to charge it."""
import re
from datetime import datetime, timezone

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.methods import AnswerPreCheckoutQuery, CopyMessage, RefundStarPayment, SendDocument, SendInvoice, SendPhoto
from aiogram.types import StarTransaction, TransactionPartnerUser, User

from jobsbot import cvmake
from jobsbot.wallet import PAY_TO, check_stars, read_account

from .conftest import ADMIN

ANSWERS = ["أحمد محمود السيد", "محاسب تكاليف", "٠١٠١٢٣٤٥٦٧٨", "ahmed@example.com", "القاهرة", None, None, None]


@pytest.fixture
def feed(dp, bot):
    async def run(*updates):
        for u in updates:
            await dp.feed_update(bot, u)
    return run


@pytest.fixture
def say(feed, make):
    async def run(user, *texts):
        for t in texts:
            await feed(make.text(user, t))
    return run


@pytest.fixture
def tap(feed, make):
    async def run(user, *data):
        for d in data:
            await feed(make.press(user, d))
    return run


def pressed(view):
    return {b.callback_data: b.text for row in view.reply_markup.inline_keyboard for b in row if b.callback_data}


async def fill(user, say, tap, lang="ar"):
    await say(user, "/start", "/cv")
    await tap(user, "mk:go", f"mk:lang:{lang}", "mk:next:files")
    await say(user, *(a for a in ANSWERS if a))
    await tap(user, "mk:skip:link", "mk:skip:birth", "mk:mil:done", "mk:add:jobs")
    await say(user, "محاسب", "مكتب الأمل", "2018 - 2021", "- تسجيل القيود\n- جرد المخازن")
    await tap(user, "mk:add:jobs")
    await say(user, "محاسب تكاليف", "شركة النور", "2021 - حتى الآن", "تقارير لـ 3 خطوط إنتاج")
    await tap(user, "mk:next:jobs", "mk:add:edu")
    await say(user, "بكالوريوس تجارة", "جامعة عين شمس", "2018")
    await tap(user, "mk:next:edu")
    await say(user, "Excel، SAP، محاسبة تكاليف، تحليل مالي، <جرد>", "العربية: لغة أم، الإنجليزية: جيد")
    await tap(user, "mk:skip:courses", "mk:skip:summary")


def to(tg, user, kind):
    return [c for c in tg.calls if isinstance(c, kind) and c.chat_id == user]


async def test_order_paid_written_and_delivered(say, tap, feed, make, tg, db):
    await say(1, "/start", "/cv")
    assert "<s>250</s> 99 جنيه" in tg.last_view().text
    await fill(1, say, tap, "both")
    view = tg.last_view()
    assert "راجع بياناتك" in view.text and "&lt;جرد&gt;" in view.text and "01012345678" in view.text and "199 ج" in pressed(view)["mk:make"]
    assert view.text.index("شركة النور") < view.text.index("مكتب الأمل")  # newest work first
    await tap(1, "mk:make")
    assert "المطلوب: <b>199 جنيه" in tg.last_view().text and "لسه بيتجهز" in tg.last_view().text
    await db.add_stars(1, 99, 99, "c1")
    await tap(1, "mk:buy")  # not enough for both languages
    assert not await db.cv_orders() and await db.balance(1) == 99
    await db.add_stars(1, 101, 101, "c2")
    await tap(1, "mk:make")
    assert "هيتبقى: 1 ج" in tg.last_view().text
    await tap(1, "mk:buy", "mk:buy")  # a double tap orders once
    (order,) = await db.cv_orders()
    n = order["id"]
    assert await db.balance(1) == 1 and await db.cv(1) is None
    card = [m for m in to(tg, ADMIN, type(view)) + [c for c in tg.calls if getattr(c, "chat_id", 0) == ADMIN] if "طلب جديد" in (getattr(m, "text", "") or "")][-1]
    assert "عربي + إنجليزي" in card.text and "https://wa.me/201012345678" in str(card.reply_markup)
    notes = to(tg, ADMIN, SendDocument)[-1].document.data.decode()
    assert "تسجيل القيود" in notes and "جامعة عين شمس" in notes and "<جرد>" in notes

    await tap(1, f"a:o:give:{n}", f"a:o:drop!:{n}")  # not an admin
    assert (await db.cv_order(n))["status"] == "new"
    await tap(ADMIN, "a:o", f"a:o:start:{n}", f"a:o:start:{n}")
    assert sum("بدأ يكتب" in x for x in tg.sent(1)) == 1
    await tap(ADMIN, f"a:o:send:{n}")
    assert "ابعت الملفات الأول" in tg.alerts()[-1]
    await tap(ADMIN, f"a:o:give:{n}")
    await say(ADMIN, "كلام")
    assert f"a:o:send:{n}" not in pressed(tg.last_view())
    await feed(make.file(ADMIN, "cv.pdf"), make.file(ADMIN, "cv.docx"))
    assert "استلمت 2 ملف" in tg.last_view().text and not to(tg, 1, SendDocument)
    await tap(ADMIN, f"a:o:send:{n}", f"a:o:send:{n}")
    assert [c.document for c in to(tg, 1, SendDocument)] == ["file-cv.pdf", "file-cv.docx"] and f"cvfix:{n}" in pressed([c for c in tg.calls if c.__class__.__name__ == "SendMessage" and c.chat_id == 1][-1])
    assert (await db.cv_order(n))["status"] == "done" and not await db.cv_orders()

    await tap(2, f"cvfix:{n}")  # someone else's order
    await tap(1, f"cvfix:{n}")
    await say(1, "غيّر رقم الموبايل", "محاسب")
    assert any("تعديل مطلوب" in x for x in tg.sent(ADMIN)) and (await db.cv_order(n))["status"] == "working"
    await say(1, "/cv")
    assert "بيتكتب" in tg.last_view().text and "my" in pressed(tg.last_view())

    # Lost the files: they come again, also while the change is written, but never to someone else.
    await tap(ADMIN, f"a:o:give:{n}")
    await tap(2, "my", f"my:{n}", f"my:get:{n}")
    assert "لسه معندكش طلبات" in tg.last_view().text and not to(tg, 2, SendDocument)
    await say(1, "/orders")
    assert f"my:{n}" in pressed(tg.last_view())
    await tap(1, f"my:{n}")
    assert "النسخة اللي فاتت" in tg.last_view().text and "عايز تعديل" not in str(pressed(tg.last_view()))
    await tap(1, f"my:get:{n}")
    assert len(to(tg, 1, SendDocument)) == 4
    await feed(make.file(ADMIN, "new.pdf"))
    await tap(ADMIN, f"a:o:send:{n}")
    await tap(1, f"my:get:{n}")
    assert [c.document for c in to(tg, 1, SendDocument)][4:] == ["file-new.pdf"] * 2 and f"cvfix:{n}" in pressed(tg.last_view())
    tg.errors.append(lambda m: TelegramBadRequest(m, "wrong file identifier"))
    await tap(1, f"my:get:{n}")
    assert "مقدرتش أبعت" in tg.sent(1)[-1]
    await db.pool.execute("UPDATE cv_orders SET files = '[[999, 5]]'")  # of an older version
    await tap(1, f"my:get:{n}", "home")
    assert to(tg, 1, CopyMessage)[-1].message_id == 5 and "my" in pressed(tg.last_view())


async def test_files_answer_the_questions(say, tap, feed, make, tg, db):
    await say(1, "/start", "/cv")
    await tap(1, "mk:go", "mk:lang:en")
    assert "الخطوة 2 من 16" in tg.last_view().text
    await say(1, "معنديش")
    assert "ابعت صورة أو ملف" in tg.last_view().text
    await feed(make.file(1, "old <cv>.pdf"), make.photo(1))
    assert "old &lt;cv&gt;.pdf" in tg.last_view().text and "استلمت <b>2</b>" in tg.last_view().text
    await tap(1, "mk:next:files")
    assert "بالعربي أو الإنجليزي زي ما تحب" in tg.last_view().text
    await say(1, "أحمد محمود", "Accountant")  # any language, whatever the CV's is
    await feed(make.photo(1, "late"))  # a file at another question
    assert "اتضاف لطلبك" in tg.last_view().text and "الخطوة 5 من 16" in tg.last_view().text
    await say(1, "01012345678", "a@b.co", "Cairo")
    await tap(1, "mk:skip:link", "mk:skip:birth", "mk:skip:military", *(f"mk:infile:{s}" for s in ("jobs", "edu", "skills", "langs", "courses")),
              "mk:skip:summary")
    assert "mk:make" in pressed(tg.last_view()) and tg.last_view().text.count("موجودة في الملفات") == 5
    await db.add_stars(1, 99, 99, "c1")
    await tap(1, "mk:buy")
    n = (await db.cv_orders())[0]["id"]
    assert len(to(tg, ADMIN, SendDocument)) == 2 and len(to(tg, ADMIN, SendPhoto)) == 2 and await db.balance(1) == 0

    await tap(ADMIN, f"a:o:drop:{n}")
    assert await db.balance(1) == 0
    await tap(ADMIN, f"a:o:drop!:{n}", f"a:o:drop!:{n}")
    assert await db.balance(1) == 99 and any("اتلغى" in x for x in tg.sent(1))

    # Without the files the same questions must be answered.
    await tap(1, "mk:go", "mk:lang:ar")
    await feed(make.photo(1))
    await tap(1, "mk:nofiles:files", "mk:next:files")
    await say(1, *(a for a in ANSWERS if a))
    await tap(1, "mk:skip:link", "mk:skip:birth", "mk:skip:military", "mk:infile:jobs")
    assert "الخطوة 11 من 16" in tg.last_view().text


async def test_a_failed_delivery_keeps_the_order_open(say, tap, feed, make, tg, db):
    await fill(1, say, tap)
    await db.add_stars(1, 99, 99, "c1")
    await tap(1, "mk:buy")
    n = (await db.cv_orders())[0]["id"]
    await tap(ADMIN, f"a:o:give:{n}")
    await feed(make.file(ADMIN, "cv.pdf"))
    tg.errors.append(lambda m: TelegramForbiddenError(m, "bot was blocked"))
    await tap(ADMIN, f"a:o:send:{n}")
    assert "موصلتش" in tg.alerts()[-1] and (await db.cv_order(n))["status"] == "working"
    await tap(1, "delete")
    assert (await db.cv_order(n))["data"]["name"]  # paid for, so it is still delivered
    await tap(ADMIN, f"a:o:send:{n}")
    assert (await db.cv_order(n))["data"] == {"lang": "ar"} and not (await db.cv_order(n))["files"]  # and then forgotten


async def test_leaving_and_coming_back(say, tap, tg, db):
    await say(1, "/start", "/cv")
    await tap(1, "mk:go", "mk:lang:ar", "mk:next:files")
    await say(1, "أحمد")
    assert "على الأقل اسمين" in tg.last_view().text
    await say(1, "أحمد علي", "/latest", "محاسب")  # after a command, typing is a search again
    assert (await db.cv(1))["data"].get("title") is None
    await say(1, "/cv")
    assert "mk:go" in pressed(tg.last_view())
    await tap(1, "mk:go", "mk:skip:summary", "mk:back:phone")  # buttons of other questions
    assert "الخطوة 4 من 16" in tg.last_view().text
    await tap(1, "mk:back:title")
    assert "الخطوة 3 من 16" in tg.last_view().text and "أحمد علي" in tg.last_view().text
    await tap(1, "mk:keep:name", "home")
    await say(1, "محاسب")
    assert (await db.cv(1))["data"].get("title") is None
    await tap(1, "mk:new")
    assert await db.cv(1)
    await tap(1, "mk:wipe:yes")
    assert await db.cv(1) is None


async def test_changing_answers_in_the_review(say, tap, tg, db):
    await fill(1, say, tap)
    await tap(1, "mk:edit", "mk:edit:city")
    await say(1, "الجيزة")
    assert "الجيزة" in tg.last_view().text and "mk:make" in pressed(tg.last_view())
    await tap(1, "mk:edit:lang", "mk:lang:both")
    assert "199" in pressed(tg.last_view())["mk:make"]
    await tap(1, "mk:edit:edu", "mk:del:edu:0", "mk:back:edu")
    assert "فاضل حاجة" in tg.last_view().text and "المؤهل" in tg.last_view().text
    await db.add_stars(1, 199, 199, "c")
    await tap(1, "mk:buy")
    assert not await db.cv_orders() and await db.balance(1) == 199


@pytest.mark.parametrize("step, text, good", [
    ("phone", "+20 101 234 5678", "+201012345678"), ("phone", "مش عارف", None), ("email", "a@b", None), ("email", "a@b.co", "a@b.co"),
    ("skills", "- Excel\n• SAP, Excel", ["Excel", "SAP"]), ("jobs.duties", "1. جرد، ومتابعة\n2) بيع", ["جرد، ومتابعة", "بيع"]),
    ("jobs.dates", "2021 - 2023", "2021 - 2023"), ("title", "x" * 101, None), ("skills", "،،", None),
])
def test_reading_answers(step, text, good):
    value, wrong = cvmake.read(step, text)
    assert value == good and bool(wrong) == (good is None)


def test_long_answers_fit_in_a_message():
    job = {"title": "x" * 100, "company": "y" * 100, "dates": "2020", "duties": ["<" * 300] * 4}
    data = {"lang": "ar", "name": "أ ب", "title": "محاسب", "phone": "01012345678", "jobs": [job] * 8}
    assert "والباقي محفوظ" in cvmake.preview(data) and len(re.sub("&lt;", "<", cvmake.preview(data))) < 3000


# ---- wallet ----

async def test_transfer_reviewed_by_the_admin(say, tap, feed, make, tg, db):
    async def last():
        return await db.pool.fetchval("SELECT max(id) FROM topups")
    await fill(1, say, tap)
    await tap(1, "pay:top")
    assert "لسه بيتجهز" in tg.last_view().text
    await tap(ADMIN, "a:pay:wallet")
    await say(ADMIN, "رقمي", "01099999999")
    assert "01099999999" in tg.last_view().text
    await tap(1, "pay:top")
    assert set(pressed(tg.last_view())) == {"pay:m:wallet", "pay", "home"}
    await tap(1, "pay:m:wallet", "pay:a:wallet:99")
    assert "01099999999" in tg.last_view().text
    await tap(1, "pay:a:wallet:7", "pay:a:wallet:99")
    await say(1, "حوّلت خلاص")
    assert "ابعت الرقم" in tg.last_view().text and not await db.next_topup()
    await feed(make.photo(1, caption="من 01012345678"))
    card = [c for c in tg.calls if isinstance(c, SendPhoto) and c.chat_id == ADMIN][-1]
    assert card.photo == "file-u1" and "01012345678" in card.caption and "🚨" not in card.caption
    assert await db.balance(1) == 0
    await tap(1, "pay:a:wallet:99")
    assert "لسه بيتراجع" in tg.alerts()[-1]
    n = await last()
    await tap(1, f"a:t:ok:{n}", "a:pay")  # not an admin
    assert await db.balance(1) == 0
    await tap(ADMIN, f"a:t:ok:{n}", f"a:t:ok:{n}", f"a:t:no:{n}")
    assert await db.balance(1) == 99 and "اتراجع خلاص" in tg.alerts()[-1]
    assert [c for c in tg.calls if isinstance(c, SendPhoto)] and "mk:make" in str([c.reply_markup for c in tg.calls if getattr(c, "chat_id", 0) == 1][-1])

    # The same picture again: the admin is warned, and gives another amount.
    await tap(1, "pay:a:wallet:199")
    await feed(make.photo(1))
    await tap(ADMIN, "a:t:next")
    assert "🚨" in [c for c in tg.calls if isinstance(c, SendPhoto)][-1].caption
    await tap(ADMIN, f"a:t:other:{await last()}")
    await say(ADMIN, "كتير", "50")
    assert await db.balance(1) == 149
    await tap(1, "pay:sent:wallet:99")  # a button of the version before
    await feed(make.photo(1, "u3"))
    await tap(ADMIN, f"a:t:no:{await last()}")
    assert await db.balance(1) == 149 and any("متأكد" in t or "نتأكد" in t for t in tg.sent(1))
    await tap(1, "pay", "pay:log:0")
    assert "+50 ج" in tg.last_view().text
    await tap(ADMIN, "a:pay:wallet:off")
    await tap(1, "pay:a:wallet:99")
    assert "لسه بيتجهز" in tg.last_view().text
    await tap(1, "delete")
    assert await db.balance(1) == 149 and not await db.pool.fetchval("SELECT count(sender) + count(photo) FROM topups")


async def test_paying_with_stars(say, tap, feed, make, tg, db, bot, settings):
    await say(1, "/start", "/wallet")
    await tap(ADMIN, "a:pay:stars")
    await say(ADMIN, "105")
    assert "105 نجمة" in tg.last_view().text and "70" in tg.last_view().text
    await tap(1, "pay:top", "pay:m:stars", "pay:a:stars:199")
    invoice = [c for c in tg.calls if isinstance(c, SendInvoice)][-1]
    assert invoice.currency == "XTR" and invoice.prices[0].amount == 209
    answers = lambda: [c.ok for c in tg.calls if isinstance(c, AnswerPreCheckoutQuery)]  # noqa: E731
    await feed(make.checkout(1, invoice.payload, 209), make.checkout(1, invoice.payload, 199), make.checkout(2, invoice.payload, 209),
               make.checkout(1, "x", 209))
    assert answers() == [True, False, False, False]
    await feed(make.paid(1, invoice.payload, 209, "ch1"), make.paid(1, invoice.payload, 209, "ch1"))
    assert await db.balance(1) == 199

    # The bot missed the message of a second payment, and finds it in Telegram's list.
    person = TransactionPartnerUser(transaction_type="invoice_payment", user=User(id=1, is_bot=False, first_name="U"), invoice_payload="stars:1:99")
    now = datetime.now(timezone.utc)
    tg.payments = (StarTransaction(id="ch1", amount=209, date=now, source=person.model_copy(update={"invoice_payload": invoice.payload})),
                   StarTransaction(id="ch2", amount=105, date=now, source=person), StarTransaction(id="ch0", amount=5, date=now))
    await check_stars(bot, db, settings)
    await check_stars(bot, db, settings)
    assert await db.balance(1) == 298 and await db.option("stars_seen", 0) == 3

    entry = await db.pool.fetchval("SELECT id FROM ledger WHERE ref = 'stars:ch2'")
    await tap(ADMIN, f"a:t:back:{entry}")
    assert await db.balance(1) == 298
    await tap(ADMIN, f"a:t:back!:{entry}", f"a:t:back!:{entry}")
    refunds = [c for c in tg.calls if isinstance(c, RefundStarPayment)]
    assert len(refunds) == 1 and refunds[0].telegram_payment_charge_id == "ch2" and await db.balance(1) == 199


async def test_a_refused_refund_changes_nothing(say, tap, tg, db, bot, monkeypatch):
    await say(1, "/start")
    entry = await db.add_stars(1, 100, 100, "c")

    async def refuse(self, *a, **k):
        raise TelegramBadRequest(RefundStarPayment(user_id=1, telegram_payment_charge_id="c"), "CHARGE_ALREADY_REFUNDED")
    monkeypatch.setattr(type(bot), "refund_star_payment", refuse)
    await tap(ADMIN, f"a:t:back!:{entry}")
    assert await db.balance(1) == 100


async def test_support_and_terms(say, tap, tg):
    await say(1, "/start", "/terms", "/paysupport", "دفعت ومجاش حاجة")
    assert "وصلت للإدارة" in tg.sent(1)[-1] and any("مشكلة في الدفع" in t for t in tg.sent(ADMIN))


def test_no_dark_symbols():
    import jobsbot
    from pathlib import Path
    for name in ("cvmake.py", "wallet.py", "orders.py"):
        assert not re.search("[➕➖✖✔]", (Path(jobsbot.__file__).parent / name).read_text(encoding="utf-8"))


async def test_instapay_message_becomes_a_button(say, tap, tg):
    shared = "https://ipn.eg/S/someone/instapay/5Abc12\nاضغط الرابط لارسال نقود الي\nsomeone@instapay\nPowered by InstaPay"
    await say(1, "/start")
    await tap(ADMIN, "a:pay:instapay")
    await say(ADMIN, "مش عارف", shared)
    assert "someone@instapay" in tg.last_view().text
    await tap(1, "pay:a:instapay:99")
    view = tg.last_view()
    links = [(b.url, b.copy_text and b.copy_text.text) for row in view.reply_markup.inline_keyboard for b in row]
    assert ("https://ipn.eg/S/someone/instapay/5Abc12", None) in links and (None, "someone@instapay") in links
    assert "<code>someone@instapay</code>" in view.text
    assert read_account("wallet", "الرقم ٠١٠ ١٢٣٤ ٥٦٧٨") == "01012345678" and read_account("wallet", "0101234567") is None


async def test_accounts_are_filled_in_once(db):
    assert read_account("wallet", PAY_TO["wallet"]) == PAY_TO["wallet"] and read_account("instapay", PAY_TO["instapay"]) == PAY_TO["instapay"]
    await db.set_pay_to("wallet", "01000000000")
    await db.seed_pay_to(PAY_TO)
    assert await db.pay_to() == {**PAY_TO, "wallet": "01000000000"}
    await db.set_pay_to("instapay", None)
    await db.seed_pay_to(PAY_TO)
    assert await db.pay_to() == {"wallet": "01000000000"}


async def test_link_that_opens_the_order(say, tg, db):
    await db.pool.execute("INSERT INTO links (name, code) VALUES ('جروب', '01')")
    await say(1, "/start order-01")
    assert "فريق عمل متكامل" in tg.last_view().text and "mk:go" in pressed(tg.last_view())
    await say(2, "/start order")
    assert "mk:go" in pressed(tg.last_view())
    assert (await db.user(1))["source"] == "01"


async def test_paying_for_a_cv_places_the_order(say, tap, feed, make, tg, db):
    await db.set_pay_to("wallet", "01099999999")
    await fill(1, say, tap, "both")
    await db.add_stars(1, 50, 50, "c1")
    await tap(1, "mk:make")
    assert "المطلوب: <b>149 جنيه" in tg.last_view().text and "pay:cv:wallet" in pressed(tg.last_view())
    await tap(1, "pay:cv:wallet")
    assert "149 جنيه" in tg.last_view().text and "01099999999" in tg.last_view().text
    assert len(re.findall(r"01\d{9}", tg.last_view().text)) == 1  # no other number to transfer to by mistake
    await feed(make.photo(1))
    assert "لوحده" in tg.sent(1)[-1] and not await db.cv_orders()
    card = to(tg, ADMIN, SendPhoto)[-1]
    assert "دفع طلب CV" in card.caption and "حوّل من" not in card.caption
    n = (await db.next_topup())["id"]
    await tap(ADMIN, f"a:t:ok:{n}", f"a:t:ok:{n}")
    assert len(await db.cv_orders()) == 1 and await db.balance(1) == 0
    assert "وصلنا الدفع (149 ج)" in tg.sent(1)[-1] and any("طلب جديد" in x for x in tg.sent(ADMIN))
    await tap(1, "pay:cv:wallet", "mk:buy")  # old buttons
    assert len(await db.cv_orders()) == 1 and not await db.next_topup()


async def test_a_changed_or_short_payment_does_not_order(say, tap, feed, make, tg, db):
    await db.set_pay_to("wallet", "01099999999")
    await fill(1, say, tap)
    await tap(1, "mk:make", "pay:cv:wallet")
    await feed(make.photo(1))
    n = (await db.next_topup())["id"]
    await tap(1, "mk:edit:city")  # in the middle of a change
    await tap(ADMIN, f"a:t:ok:{n}")
    assert not await db.cv_orders() and await db.balance(1) == 99 and "اتضاف 99" in tg.sent(1)[-1]
    await say(1, "الجيزة")
    await tap(1, "mk:edit:lang", "mk:lang:both", "mk:make", "pay:cv:wallet")
    await feed(make.photo(1, "u2"))
    n = (await db.next_topup())["id"]
    await tap(ADMIN, f"a:t:other:{n}")
    await say(ADMIN, "60")
    assert not await db.cv_orders() and await db.balance(1) == 159
    await tap(1, "mk:make")
    assert "المطلوب: <b>40 جنيه" in tg.last_view().text
    await tap(1, "pay:cv:wallet")
    await feed(make.photo(1, "u3"))
    n = (await db.next_topup())["id"]
    await tap(ADMIN, f"a:t:no:{n}")
    assert "mk:make" in str([c.reply_markup for c in tg.calls if getattr(c, "chat_id", 0) == 1][-1]) and await db.balance(1) == 159


async def test_stars_for_a_cv_place_the_order(say, tap, feed, make, tg, db):
    await db.set_option("stars", 100)
    await fill(1, say, tap)
    await tap(1, "mk:make", "pay:cv:stars")
    invoice = [c for c in tg.calls if isinstance(c, SendInvoice)][-1]
    assert invoice.payload == "stars:1:99:cv" and invoice.prices[0].amount == 99
    await feed(make.checkout(1, invoice.payload, 99), make.paid(1, invoice.payload, 99, "ch"), make.paid(1, invoice.payload, 99, "ch"),
               make.checkout(1, invoice.payload, 99))
    assert [c.ok for c in tg.calls if isinstance(c, AnswerPreCheckoutQuery)] == [True, False]  # nothing is due any more
    assert len(await db.cv_orders()) == 1 and await db.balance(1) == 0


@pytest.mark.parametrize("method, wrong, text, kept", [
    ("wallet", "010123", "من ٠١٠ ١٢٣٤ ٥٦٧٨", "01012345678"), ("instapay", "تم", "someone@instapay", "someone@instapay")])
async def test_the_sender_alone_is_enough(say, tap, tg, db, method, wrong, text, kept):
    await db.set_pay_to(method, "01099999999")
    await fill(1, say, tap)
    await tap(1, "mk:make", f"pay:cv:{method}")
    await say(1, wrong)
    assert not await db.next_topup()
    await say(1, text)
    t = await db.next_topup()
    assert t["sender"] == kept and not to(tg, ADMIN, SendPhoto) and any("طلب شحن" in x and kept in x for x in tg.sent(ADMIN))
    await tap(ADMIN, "a:t:next", f"a:t:ok:{t['id']}")
    assert len(await db.cv_orders()) == 1
