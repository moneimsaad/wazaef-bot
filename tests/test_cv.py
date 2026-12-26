"""The CV steps, the files, the wallet and both ways to charge it."""
import re
import unicodedata
from datetime import datetime, timezone
from io import BytesIO

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import AnswerPreCheckoutQuery, RefundStarPayment, SendDocument, SendInvoice, SendPhoto
from aiogram.types import StarTransaction, TransactionPartnerUser, User
from docx import Document
from pypdf import PdfReader

from jobsbot import cvmake
from jobsbot.cvfile import files, pdf
from jobsbot.wallet import check_stars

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


async def fill(user, say, tap):
    await say(user, "/start", "/cv")
    await tap(user, "mk:go", "mk:lang:ar")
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


async def test_steps_then_payment_then_files(say, tap, feed, make, tg, db):
    await fill(1, say, tap)
    view = tg.last_view()
    assert "راجع الـ CV" in view.text and "&lt;جرد&gt;" in view.text and "01012345678" in view.text
    assert view.text.index("شركة النور") < view.text.index("مكتب الأمل")  # newest work first
    await tap(1, "mk:make")
    assert "رصيدك: 0 ج" in tg.last_view().text and "pay:top" in pressed(tg.last_view())
    await tap(1, "mk:buy")  # nothing to pay with
    assert not [c for c in tg.calls if isinstance(c, SendDocument)] and await db.balance(1) == 0

    await db.add_stars(1, 100, 100, "c1")
    await tap(1, "mk:make")
    assert "هيتبقى: 0 ج" in tg.last_view().text
    await tap(1, "mk:buy", "mk:buy")  # a double tap pays once
    names = [c.document.filename for c in tg.calls if isinstance(c, SendDocument)]
    assert names == ["أحمد_محمود_السيد_CV.pdf", "أحمد_محمود_السيد_CV.docx"] * 2 and await db.balance(1) == 0

    # Changing it is free for the same person, and another name is another CV.
    await tap(1, "mk:go", "mk:edit:city")
    await say(1, "الجيزة")
    assert "مدفوع" in tg.last_view().text and "الجيزة" in tg.last_view().text
    before = len(tg.calls)
    await tap(1, "mk:make")
    assert sum(isinstance(c, SendDocument) for c in tg.calls[before:]) == 2
    await tap(1, "mk:edit:name")
    await say(1, "منى علي")
    await tap(1, "mk:make")
    assert "رصيدك: 0 ج" in tg.last_view().text
    await db.pool.execute("UPDATE cvs SET paid_name = 'منى علي', paid_at = now() - interval '8 days'")
    assert not (await db.cv(1))["paid"]


async def test_nothing_is_paid_when_the_files_fail(say, tap, tg, db, monkeypatch):
    await fill(1, say, tap)
    await db.add_stars(1, 100, 100, "c1")

    def broken(cv):
        raise RuntimeError("no font")
    monkeypatch.setattr(cvmake, "files", broken)
    await tap(1, "mk:buy")
    assert "مشكلة" in tg.last_view().text and await db.balance(1) == 100


async def test_leaving_and_coming_back(say, tap, tg, db):
    await say(1, "/start", "/cv")
    await tap(1, "mk:go", "mk:lang:ar")
    await say(1, "أحمد")
    assert "على الأقل اسمين" in tg.last_view().text
    await say(1, "أحمد علي", "/latest", "محاسب")  # after a command, typing is a search again
    assert (await db.cv(1))["data"].get("title") is None
    await say(1, "/cv")
    assert "mk:go" in pressed(tg.last_view())
    await tap(1, "mk:go")
    assert "الخطوة 3 من 15" in tg.last_view().text
    await tap(1, "mk:skip:summary", "mk:back:phone")  # buttons of other questions
    assert "الخطوة 3 من 15" in tg.last_view().text
    await tap(1, "mk:back:title")
    assert "الخطوة 2 من 15" in tg.last_view().text and "أحمد علي" in tg.last_view().text
    await tap(1, "mk:keep:name", "home")
    await say(1, "محاسب")
    assert (await db.cv(1))["data"].get("title") is None
    await tap(1, "mk:new")
    assert await db.cv(1)
    await tap(1, "mk:wipe:yes")
    assert await db.cv(1) is None


async def test_english_cv_takes_english_only(say, tap, tg, db):
    await say(1, "/start", "/cv")
    await tap(1, "mk:go", "mk:lang:en")
    await say(1, "أحمد محمود")
    assert "بالإنجليزي" in tg.last_view().text and "mk:lang:ar" in pressed(tg.last_view())
    await say(1, "Ahmed Mahmoud")
    assert (await db.cv(1))["step"] == "title"
    await fill(2, say, tap)
    await tap(2, "mk:edit:lang", "mk:lang:en")
    assert "لسه مكتوب بالعربي" in tg.last_view().text
    await tap(2, "mk:buy")
    assert "ناقصه" in tg.last_view().text


@pytest.mark.parametrize("step, text, good", [
    ("phone", "+20 101 234 5678", "+201012345678"), ("phone", "مش عارف", None), ("email", "a@b", None), ("email", "a@b.co", "a@b.co"),
    ("skills", "- Excel\n• SAP, Excel", ["Excel", "SAP"]), ("jobs.duties", "1. جرد، ومتابعة\n2) بيع", ["جرد، ومتابعة", "بيع"]),
    ("jobs.dates", "2021 - 2023", "2021 - 2023"), ("title", "x" * 101, None), ("skills", "،،", None),
])
def test_reading_answers(step, text, good):
    value, wrong = cvmake.read(step, text, "ar")
    assert value == good and bool(wrong) == (good is None)


FULL = {"lang": "ar", "name": "أحمد الأمير", "title": "محاسب", "phone": "01012345678", "email": "a@b.co", "city": "القاهرة",
        "military": "exempt", "birth": "28", "jobs": [{"title": "محاسب", "company": "شركة الأمل 😀", "dates": "2020 - الآن",
                                                      "duties": ["إدارة الحسابات الأساسية والإقفال", "x" * 900]}] * 8,
        "edu": [{"degree": "بكالوريوس", "school": "عين شمس", "year": "2018"}], "skills": ["Excel", "تحليل مالي"],
        "langs": ["الإنجليزية: جيد"], "courses": ["CMA"]}


def test_files_hold_text_that_programs_can_read():
    (_, made), (_, word) = files(FULL)
    text = unicodedata.normalize("NFKC", " ".join(p.extract_text() for p in PdfReader(BytesIO(made)).pages))
    for piece in ("أحمد", "الأمير", "الملخص", "الخبرة", "المؤهلات", "الأساسية", "الإقفال", "01012345678", "a@b.co", "إعفاء"):
        assert piece in text, piece
    doc = Document(BytesIO(word))
    lines = [p.text for p in doc.paragraphs]
    assert "الخبرة العملية" in lines and "إدارة الحسابات الأساسية والإقفال" in lines and not doc.tables
    english = {**FULL, "lang": "en", "name": "Sara Ali", "title": "Nurse", "jobs": [], "summary": "Caring – calm. 😀"}
    text = PdfReader(BytesIO(pdf(english))).pages[0].extract_text()
    assert "Professional Summary" in text and "Work Experience" not in text and "Exempted" in text and "calm" in text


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
    await tap(1, "pay:m:wallet", "pay:a:wallet:100")
    assert "01099999999" in tg.last_view().text
    await tap(1, "pay:a:wallet:7", "pay:sent:wallet:100")
    await say(1, "01012345678", "بعتها")
    assert "صورة" in tg.last_view().text
    await feed(make.photo(1))
    card = [c for c in tg.calls if isinstance(c, SendPhoto) and c.chat_id == ADMIN][-1]
    assert card.photo == "file-u1" and "01012345678" in card.caption and "🚨" not in card.caption
    assert await db.balance(1) == 0
    await tap(1, "pay:sent:wallet:100")
    assert "لسه بيتراجع" in tg.alerts()[-1]
    await tap(1, "a:t:ok:1", "a:pay")  # not an admin
    assert await db.balance(1) == 0
    await tap(ADMIN, "a:t:ok:1", "a:t:ok:1", "a:t:no:1")
    assert await db.balance(1) == 100 and "اتراجع خلاص" in tg.alerts()[-1]
    assert [c for c in tg.calls if isinstance(c, SendPhoto)] and "mk:make" in str([c.reply_markup for c in tg.calls if getattr(c, "chat_id", 0) == 1][-1])

    # The same picture again: the admin is warned, and gives another amount.
    await tap(1, "pay:sent:wallet:200")
    await say(1, "01012345678")
    await feed(make.photo(1))
    await tap(ADMIN, "a:t:next")
    assert "🚨" in [c for c in tg.calls if isinstance(c, SendPhoto)][-1].caption
    await tap(ADMIN, f"a:t:other:{await last()}")
    await say(ADMIN, "كتير", "50")
    assert await db.balance(1) == 150
    await tap(1, "pay:sent:wallet:100")
    await say(1, "01012345678")
    await feed(make.photo(1, "u3"))
    await tap(ADMIN, f"a:t:no:{await last()}")
    assert await db.balance(1) == 150 and any("متأكد" in t or "نتأكد" in t for t in tg.sent(1))
    await tap(1, "pay", "pay:log:0")
    assert "+50 ج" in tg.last_view().text
    await tap(ADMIN, "a:pay:wallet:off")
    await tap(1, "pay:a:wallet:100")
    assert "لسه بيتجهز" in tg.last_view().text
    await tap(1, "delete")
    assert await db.balance(1) == 150 and not await db.pool.fetchval("SELECT count(sender) + count(photo) FROM topups")


async def test_paying_with_stars(say, tap, feed, make, tg, db, bot, settings):
    await say(1, "/start", "/wallet")
    await tap(ADMIN, "a:pay:stars")
    await say(ADMIN, "105")
    assert "105 نجمة" in tg.last_view().text and "70" in tg.last_view().text
    await tap(1, "pay:top", "pay:m:stars", "pay:a:stars:200")
    invoice = [c for c in tg.calls if isinstance(c, SendInvoice)][-1]
    assert invoice.currency == "XTR" and invoice.prices[0].amount == 210
    answers = lambda: [c.ok for c in tg.calls if isinstance(c, AnswerPreCheckoutQuery)]  # noqa: E731
    await feed(make.checkout(1, invoice.payload, 210), make.checkout(1, invoice.payload, 200), make.checkout(2, invoice.payload, 210),
               make.checkout(1, "x", 210))
    assert answers() == [True, False, False, False]
    await feed(make.paid(1, invoice.payload, 210, "ch1"), make.paid(1, invoice.payload, 210, "ch1"))
    assert await db.balance(1) == 200

    # The bot missed the message of a second payment, and finds it in Telegram's list.
    person = TransactionPartnerUser(transaction_type="invoice_payment", user=User(id=1, is_bot=False, first_name="U"), invoice_payload="stars:1:100")
    now = datetime.now(timezone.utc)
    tg.payments = (StarTransaction(id="ch1", amount=210, date=now, source=person.model_copy(update={"invoice_payload": invoice.payload})),
                   StarTransaction(id="ch2", amount=105, date=now, source=person), StarTransaction(id="ch0", amount=5, date=now))
    await check_stars(bot, db, settings)
    await check_stars(bot, db, settings)
    assert await db.balance(1) == 300 and await db.option("stars_seen", 0) == 3

    entry = await db.pool.fetchval("SELECT id FROM ledger WHERE ref = 'stars:ch2'")
    await tap(ADMIN, f"a:t:back:{entry}")
    assert await db.balance(1) == 300
    await tap(ADMIN, f"a:t:back!:{entry}", f"a:t:back!:{entry}")
    refunds = [c for c in tg.calls if isinstance(c, RefundStarPayment)]
    assert len(refunds) == 1 and refunds[0].telegram_payment_charge_id == "ch2" and await db.balance(1) == 200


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
    for name in ("cvmake.py", "wallet.py"):
        assert not re.search("[➕➖✖✔]", (Path(jobsbot.__file__).parent / name).read_text(encoding="utf-8"))
