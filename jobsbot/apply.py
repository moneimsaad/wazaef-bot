"""«قدّملي»: the subscriber's CV is sent to the company of an ad, in their name and with their consent.

The bot keeps their details, shows the exact message for each job, and hands the admin everything needed to send
it. Sending and answering the company happen outside the bot; the admin records here what came of it."""
import logging
import re
from datetime import datetime, timezone
from html import escape
from urllib.parse import quote

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message

from .admin import IsAdmin
from .config import Settings
from .cvmake import HOME, Waiting, file_of, read
from .cvread import read_cv
from .db import Database
from .orders import send_files, tell, who
from .panel import PANEL
from .screens import BLUE, GREEN, RED, View, button, keyboard, rows_of
from .telegram import ack, bot_name, show
from .template import parse, reach, short_title

log = logging.getLogger(__name__)
PER_DAY = 5  # requests of one user in 24 hours: each one is sent and followed by hand
LONGEST = 500  # of the message to the company
STEPS = ["cv", "name", "phone", "slots", "wanted"]  # name and phone are asked only when the CV did not tell them
MORE = ["least", "start", "place", "leave"]  # never asked: whoever wants to adds them from «بياناتي»
OPTIONAL = {"wanted", *MORE}
NAMES = {"cv": "الـ CV", "name": "الاسم", "phone": "الموبايل", "slots": "مواعيد الإنترفيو", "wanted": "المرتب المطلوب",
         "least": "أقل مرتب", "start": "تستلم الشغل", "place": "مكان الإنترفيو", "leave": "سبب ترك الشغل"}
ASK = {
    "cv": ("📎 ابعت الـ CV بتاعك هنا، PDF أو Word.\n\nهناخد بياناتك منه، ومش هنسألك غير على مواعيد الإنترفيو والمرتب.", None),
    "name": ("👤 مقدرناش نقرا اسمك من الـ CV. اسمك إيه؟", "أحمد محمود السيد"),
    "phone": ("📱 مقدرناش نقرا موبايلك من الـ CV. اكتبه هنا، واتأكد إنه موجود في الـ CV لأن الشركة هتكلمك عليه.", "01012345678"),
    "slots": ("📅 إيه المواعيد اللي تناسبك للإنترفيو؟\n\nاختار الأيام والوقت ودوس «تمام»، أو اكتبهم في رسالة.", None),
    "wanted": ("💰 المرتب اللي تطلبه في الشهر؟", "12000 جنيه"),
    "least": ("💰 أقل مرتب تقبله؟\n\n🔒 للفريق بس، ومش هنقوله للشركة.", "10000 جنيه"),
    "start": ("🗓 تقدر تستلم الشغل إمتى؟", "بعد أسبوعين"),
    "leave": ("🚪 سبت آخر شغل ليه، أو عايز تسيبه ليه؟", "بدوّر على فرصة أكبر"),
    "place": ("🏢 الإنترفيو يكون فين؟", None),
}
CHOICES = {"place": {"both": "الاتنين ينفعوا", "office": "🏢 في المقر", "online": "💻 أونلاين"}}
DAYS = ["السبت", "الأحد", "الاثنين", "الثلاثاء", "الأربعاء", "الخميس"]
TIMES = ["الصبح", "بعد الضهر", "بالليل"]
STATUS = {"new": "⏳ بيتراجع", "sent": "📨 اتبعت للشركة", "meeting": "📅 إنترفيو", "rejected": "🙏 الشركة اعتذرت",
          "closed": "🔕 مفيش رد", "unfit": "↩️ متبعتش", "cancelled": "❌ لغيته"}
OPEN = ("new", "sent", "meeting")
FRONT = button("📨 قدّملي", "ap")
CONSENT = (
    "<b>لما توافق، إنت بتسمح لنا بالآتي:</b>\n"
    "• نبعت الـ CV ونكلّم الشركة <b>باسمك</b> على واتساب أو الإيميل، للوظايف اللي تختارها إنت بس\n"
    "• نرد على أسئلة الشركة من البيانات دي ومن الـ CV، ونتفق على ميعاد إنترفيو من مواعيدك\n"
    "• الفريق يستخدم مساعد ذكي (AI) في الكتابة والرد، فبياناتك هتوصله\n\n"
    "المكالمات والاختبارات والعروض عليك إنت، وأي سؤال مش هنا هنرجعلك فيه. "
    "وتقدر تمسح بياناتك في أي وقت."
)


def ready(data: dict | None) -> bool:
    return bool(data) and bool(data.get("agreed")) and not missing(data)


def missing(data: dict) -> list[str]:
    return [s for s in STEPS if s not in OPTIONAL and not data.get(s)]


def value_of(step: str, data: dict) -> str:
    value = data.get(step)
    if not value:
        return "-"
    if step == "cv":
        return "، ".join(f["name"] for f in value)
    return CHOICES[step][value] if step in CHOICES else value


def summary(data: dict) -> str:
    return "\n".join(f"<b>{NAMES[s]}:</b> {escape(value_of(s, data))}" for s in STEPS + MORE if data.get(s) or s not in OPTIONAL)


def slots_text(pick: dict) -> str:
    """{"d": [0, 2], "t": [1]} -> "السبت، الاثنين - بعد الضهر"."""
    days = "، ".join(DAYS[n] for n in sorted(pick.get("d") or [])) or "أي يوم"
    times = "، ".join(TIMES[n] for n in sorted(pick.get("t") or [])) or "أي وقت"
    return f"{days} - {times}"


def first_message(data: dict, title: str) -> str:
    """Says the same for a man and a woman. The experience is in the CV that goes with it."""
    return (f"السلام عليكم، أنا {data['name']}، بقدّم على وظيفة {title[:80]} المعلن عنها. "
            "بعت لحضرتك الـ CV، ولو محتاج أي تفاصيل تانية أنا تحت أمرك.")[:LONGEST]


# ---- the user's screens ----

async def front(user_id: int, db: Database) -> View:
    data = await db.apply_profile(user_id)
    if not ready(data):
        started = bool(data)
        return (
            "<b>📨 متقدّمش تاني... إحنا هنقدّملك!</b>\n\n"
            "1️⃣ ابعت الـ CV <b>مرة واحدة</b>، وقول مواعيدك للإنترفيو\n"
            "2️⃣ دوس «📨 قدّملي عليها» تحت أي وظيفة تعجبك\n"
            "3️⃣ شوف الرسالة ووافق عليها، وإحنا نبعتها للشركة ونتابع الرد\n\n"
            "ولو الشركة طلبت إنترفيو، هيوصلك الميعاد هنا.",
            keyboard([button("▶️ كمّل بياناتك" if started else "🚀 يلا نبدأ", "ap:go", GREEN)], [HOME]))
    requests = await db.apply_requests(user_id)
    text = "<b>📨 قدّملي</b>\n\n✅ بياناتك جاهزة. اختار وظيفة، أو دوس «📨 قدّملي عليها» تحت أي وظيفة توصلك."
    if requests:
        text += "\n\n<b>طلباتك:</b>"
    return text, keyboard(
        [button("💼 اختار وظيفة", "ap:jobs", GREEN)],
        *([button(f"{STATUS[r['status']]} • {short_title(r['body'])[:34]}", f"ap:my:{r['id']}")] for r in requests),
        [button("✏️ بياناتي والـ CV", "ap:me"), HOME])


async def question(user_id: int, step: str, data: dict, db: Database) -> View:
    await db.wait_for(user_id, f"ap:{step}")
    editing = bool(data.get("seen"))
    text = f"<b>✏️ تعديل: {NAMES[step]}</b>" if editing else "<b>📨 بياناتك للتقديم</b>"
    asked, example = ASK[step]
    if data.get(step) and step in ("name", "phone"):
        asked = f"✏️ اكتب {NAMES[step]} الصح:"
    text += f"\n\n{asked}"
    if data.get(step):
        text += f"\n\nالمكتوب دلوقتي: <b>{escape(value_of(step, data))}</b>"
    if example:
        text += f"\n\n<i>مثال: {escape(example)}</i>\n\n✍️ اكتب الإجابة في رسالة."
    rows = rows_of([button(name, f"ap:set:{step}:{key}", BLUE) for key, name in CHOICES.get(step, {}).items()], 2)
    if step == "slots":
        pick = data.get("pick") or {}

        def option(kind: str, n: int, name: str):
            on = n in (pick.get(kind) or [])
            return button(("✅ " if on else "⬜ ") + name, f"ap:pick:{kind}{n}", GREEN if on else None)

        rows = [*rows_of([option("d", n, name) for n, name in enumerate(DAYS)], 3), [option("t", n, name) for n, name in enumerate(TIMES)],
                [button("👍 تمام" if pick.get("d") or pick.get("t") else "🗓 أي يوم وأي وقت", "ap:picked", BLUE)]]
    if step == "cv" and await db.finished_cv(user_id):
        rows.append([button("📄 استخدم الـ CV اللي عملناهولك", "ap:mycv", GREEN)])
    if data.get(step) and (step != "slots" or editing):
        rows.append([button("⏭ سيبه زي ما هو", f"ap:keep:{step}")])
    elif step in OPTIONAL:
        rows.append([button("⏭ يتحدد في الإنترفيو" if step == "wanted" else "⏭ تخطّي", f"ap:keep:{step}")])
    back = button("🔙 بياناتي", "ap:me") if editing else button("🔙 الـ CV", "ap:q:cv") if step != "cv" else FRONT
    return text, keyboard(*rows, [back, button("🏠 أكمل بعدين", "home")])


def review(data: dict) -> View:
    text = f"<b>👁 بياناتك للتقديم</b>\n\n{summary(data)}\n\n<i>الاسم والموبايل من الـ CV، راجعهم. الخبرة والمؤهل والباقي الشركة هتلاقيه في الملف.</i>"
    if not data.get("agreed"):  # what may be wrong is one tap away; the rest waits in «بياناتي»
        return f"{text}\n\n━━━━━━━━━━\n{CONSENT}", keyboard(
            [button("✅ موافق، احفظ بياناتي", "ap:agree", GREEN)], *rows_of([button(f"✏️ {NAMES[s]}", f"ap:q:{s}") for s in STEPS], 3), [HOME])
    edit = rows_of([button(f"✏️ {NAMES[s]}", f"ap:q:{s}") for s in STEPS + MORE], 2)
    return text, keyboard(*edit, [button("🗑 امسح بياناتي", "ap:wipe", RED)], [FRONT, HOME])


async def after(user_id: int, step: str, data: dict, db: Database) -> View:
    """The next question, or the review once everything is answered."""
    rest = missing(data)
    if not data.get("seen") and step in STEPS:  # the first time: whatever has no answer yet, in order
        rest = [s for s in STEPS[STEPS.index(step) + 1:] if not data.get(s)] or rest
    if rest:
        return await question(user_id, rest[0], data, db)
    data["seen"] = True
    await db.save_apply_profile(user_id, data)
    await db.wait_for(user_id, None)
    return review(data)


async def job_picker(user_id: int, db: Database) -> View:
    jobs = [j for j in await db.jobs_to_apply(user_id) if reach(j["contacts"])][:8]
    if not jobs:
        return ("مفيش وظايف جديدة ينفع نقدّملك عليها دلوقتي. أول ما توصلك وظيفة، دوس «📨 قدّملي عليها» تحتها.", keyboard([FRONT, HOME]))
    return "<b>💼 اختار وظيفة</b>\n\nدي أحدث الوظايف اللي ليها واتساب أو إيميل.", keyboard(
        *([button(f"💼 {short_title(j['body'])[:44]}", f"ap:job:{j['id']}")] for j in jobs), [FRONT, HOME])


def about_job(r: dict) -> str:
    ad = parse(r["body"])
    company = f"\n🏢 {escape(ad.company)}" if ad.company else ""
    return f"💼 <b>{escape(short_title(r['body'])[:120])}</b>{company}"


def draft_card(r: dict) -> View:
    where = "الواتساب" if r["target"].startswith("http") else "الإيميل"
    return (f"<b>📨 نقدّملك على الوظيفة دي؟</b>\n\n{about_job(r)}\n\n<b>الرسالة اللي هتتبعت باسمك على {where}، ومعاها الـ CV:</b>\n"
            f"<blockquote>{escape(r['message'])}</blockquote>\n\nاتأكد إن شروط الوظيفة تناسبك قبل ما توافق.",
            keyboard([button("✅ موافق، ابعتوها", f"ap:send:{r['id']}", GREEN)], [button("✏️ عدّل الرسالة", f"ap:text:{r['id']}")],
                     [button("❌ إلغاء", "ap")]))


def my_request(r: dict) -> View:
    text = f"{about_job(r)}\n\nالحالة: <b>{STATUS[r['status']]}</b>\nالتاريخ: {r['day']}"
    if r["meeting"]:
        text += f"\n\n<b>📅 الإنترفيو:</b>\n{escape(r['meeting'])}"
        if r["coming"] is not None:
            text += "\n\n" + ("✅ أكدت إنك هتحضر." if r["coming"] else "❌ قلت إنك مش هتقدر تحضر.")
    text += f"\n\n<b>الرسالة:</b>\n<blockquote>{escape(r['message'])}</blockquote>"
    return text, keyboard(
        coming_row(r["id"]) if r["status"] == "meeting" and r["coming"] is None else [],
        [button("❌ إلغاء الطلب", f"ap:cancel:{r['id']}", RED)] if r["status"] == "new" else [], [FRONT, HOME])


def coming_row(number: int) -> list:
    return [button("✅ هحضر", f"ap:yes:{number}", GREEN), button("❌ مش هينفع", f"ap:no:{number}", RED)]


# ---- the admin's screens ----

async def admin_list(db: Database) -> View:
    opened, testers, requests = await db.option("apply_open", 0), await db.testers(), await db.open_requests()
    text = "<b>📨 التقديم للشركات</b>\n\n" + ("🟢 مفتوحة لكل المشتركين" if opened else "🔒 مقفولة. شغالة لحسابات التجربة بس")
    if testers:
        text += "\n\n🧪 <b>حسابات التجربة:</b>\n" + "\n".join(who(t["id"], t["name"], t["username"]) for t in testers)
    text += f"\n\n<b>طلبات مفتوحة: {len(requests)}</b>" + ("" if requests else " 👌")
    return text, keyboard(
        *([button(f"{STATUS[r['status']][:2].strip()} #{r['id']} • {(r['name'] or '')[:16]} • {short_title(r['body'])[:24]}",
                  f"a:ap:card:{r['id']}", GREEN if r["status"] == "new" else None)] for r in requests),
        [button("🧪 لينك لحساب تجربة", "a:ap:link", BLUE)] + ([button("🗑 شيل حسابات التجربة", "a:ap:clear")] if testers else []),
        [button("🔒 اقفلها على المشتركين", "a:ap:close", RED) if opened else button("🚀 افتحها لكل المشتركين", "a:ap:open", GREEN)],
        [button("🔄 تحديث", "a:ap"), PANEL])


def admin_card(r: dict) -> View:
    number, status = r["id"], r["status"]
    text = (f"<b>📨 طلب تقديم #{number}</b> • {STATUS[status]}\n\nالعميل: {who(r['user_id'], r['name'], r['username'])}\n{about_job(r)}\n"
            f"الشركة: {escape(r['target'])}\n\n<b>الرسالة اللي وافق عليها:</b>\n<blockquote>{escape(r['message'])}</blockquote>")
    if r["others"]:
        text += f"\n\n⚠️ اتقدّم لنفس الشركة قبل كده {r['others']} مرة من عملاء تانيين آخر 30 يوم. خد بالك لو هتبعت من نفس الرقم."
    if r["meeting"]:
        answer = {None: "⏳ لسه العميل مردش", True: "✅ العميل هيحضر", False: "❌ العميل مش هيقدر"}[r["coming"]]
        text += f"\n\n<b>📅 الإنترفيو:</b>\n{escape(r['meeting'])}\n{answer}"
    back = [button("📋 كل الطلبات", "a:ap"), PANEL]
    if status not in OPEN:
        return text, keyboard(back)
    chat = []
    if r["target"].startswith("http"):
        link = f"{r['target']}?text={quote(r['message'], safe='')}"
        chat = [InlineKeyboardButton(text="💬 شات الشركة", url=link if status == "new" and len(link) < 2000 else r["target"])]
    ask = button("❓ اسأل العميل", f"a:ap:ask:{number}")
    kit = [button("📋 الكارت والـ CV للمساعد", f"a:ap:kit:{number}", BLUE)]
    if status == "new":
        return text, keyboard(kit, [*chat, ask], [button("✅ اتبعت للشركة", f"a:ap:sent:{number}", GREEN)],
                              [button("↩️ مش مناسب، متبعتش", f"a:ap:unfit:{number}", RED)], back)
    return text, keyboard(
        [button("📅 غيّر الميعاد" if r["meeting"] else "📅 سجّل إنترفيو", f"a:ap:meet:{number}", GREEN)], kit, [*chat, ask],
        [button("🙏 الشركة اعتذرت", f"a:ap:rejected:{number}"), button("🔕 اقفل الطلب", f"a:ap:closed:{number}")], back)


def kit_text(r: dict) -> str:
    """Everything the assistant needs, as one block to copy."""
    d = r["data"]
    lines = [f"طلب تقديم #{r['id']}", "", "■ كارت العميل", *(f"{NAMES[s]}: {re.sub('[🏢💻]', '', value_of(s, d)).strip()}" for s in STEPS + MORE if s != "cv" and d.get(s)),
             "الخبرة والمؤهل والسكن وباقي البيانات: اقراها من ملف الـ CV. أي حاجة مش موجودة هنا ولا في الملف، اسألني ومتخمنش",
             "العميل موافق على الوظيفة دي وعلى الرسالة، وإننا نرد ونتفق على ميعاد باسمه", "",
             "■ الشركة", f"ابعت على: {r['target']}", "", "■ أول رسالة (زي ما هي، ومعاها ملف الـ CV)", r["message"], "",
             "■ نص الإعلان", r["body"]]
    return "\n".join(lines)


async def tell_all(bot: Bot, settings: Settings, text: str, markup) -> None:
    for admin_id in settings.admin_ids:
        try:
            await bot.send_message(admin_id, text, reply_markup=markup, parse_mode="HTML")
        except TelegramAPIError as e:
            log.warning("could not message admin %s: %s", admin_id, e)


async def open_trial(message: Message, bot: Bot, db: Database, settings: Settings, code: int) -> None:
    """Opened from the admin's one-time link."""
    uid = message.from_user.id
    if not await db.use_trial(uid, code):
        await message.answer("اللينك ده اتستخدم أو انتهى. اطلب لينك جديد.", reply_markup=keyboard([HOME]))
        return
    await tell_all(bot, settings, "🧪 ميزة «قدّملي» اشتغلت لحساب: "
                   + who(uid, message.from_user.full_name, message.from_user.username), keyboard([button("📨 التقديم للشركات", "a:ap")], [PANEL]))
    text, markup = await front(uid, db)
    await message.answer(f"🧪 الميزة اشتغلت عندك للتجربة.\n\n{text}", reply_markup=markup, parse_mode="HTML")


def build_apply_router() -> Router:
    router, admin = Router(), Router()
    router.message.filter(F.chat.type == "private")
    admin.message.filter(IsAdmin())
    admin.callback_query.filter(IsAdmin())
    router.include_router(admin)

    async def answer(message: Message, view: View) -> None:
        await message.answer(view[0], reply_markup=view[1], parse_mode="HTML")

    # ---- the admin ----

    @admin.message(Waiting("apa"))
    async def typed(message: Message, bot: Bot, db: Database, waiting: str):
        _, what, number = waiting.split(":")
        text, r = (message.text or "").strip(), await db.apply_request(int(number))
        if r is None or r["status"] not in OPEN:
            await db.wait_for(message.from_user.id, None)
            await answer(message, await admin_list(db))
            return
        if not text or len(text) > 1000:
            await message.answer("اكتبها في رسالة نص، أقل من 1000 حرف.", reply_markup=keyboard([button("❌ إلغاء", f"a:ap:card:{number}")]))
            return
        await db.wait_for(message.from_user.id, None)
        if what == "ask":
            arrived = await tell(r["user_id"], f"❓ <b>سؤال بخصوص تقديمك</b>\n\n{about_job(r)}\n\n{escape(text)}", bot,
                                 [button("✍️ رد", f"ap:reply:{number}", GREEN)])
            note = "✅ السؤال وصل للعميل، ورده هييجيلك هنا."
        else:
            await db.set_meeting(r["id"], text)
            arrived = await tell(r["user_id"], f"📅 <b>عندك إنترفيو!</b>\n\n{about_job(r)}\n\n{escape(text)}\n\nهتحضر؟", bot, coming_row(r["id"]))
            note = "✅ الميعاد وصل للعميل، وهيوصلك رده."
        await message.answer(note if arrived else "⚠️ الرسالة موصلتش للعميل. ممكن يكون حظر البوت، كلّمه على موبايله.")
        await answer(message, admin_card(await db.apply_request(r["id"])))

    @admin.callback_query(F.data.regexp(r"^a:ap(:(link|clear|open!?|close)|:(card|kit|ask|meet|sent|unfit|rejected|closed):\d{1,18})?$"))
    async def manage(query: CallbackQuery, bot: Bot, db: Database):
        uid = query.from_user.id
        _, _, action, raw_id = [*query.data.split(":"), "", ""][:4]
        await db.user(uid)
        await db.wait_for(uid, None)
        note = None
        if not raw_id:
            if action == "link":
                link = f"https://t.me/{await bot_name(bot)}?start=try_{await db.new_trial_code()}"
                await ack(query)
                await show(query, bot, "<b>🧪 لينك التجربة</b>\n\nافتحه من حساب تليجرام اللي عايز تجرب عليه، ودوس Start:\n\n"
                           f"<code>{link}</code>\n\nبيشتغل <b>مرة واحدة</b> لأول حساب يفتحه، وهيوصلك اسم الحساب. لينك جديد بيلغي القديم.",
                           keyboard([button("🔙 التقديم للشركات", "a:ap"), PANEL]))
                return
            if action == "open":
                await ack(query)
                await show(query, bot, "🚀 <b>نفتح «قدّملي» لكل المشتركين؟</b>\n\nالزرار هيظهر تحت الوظايف الجديدة وفي الرئيسية، "
                           f"وكل مشترك يقدر يطلب لحد {PER_DAY} في اليوم. كل طلب محتاج إنت أو المساعد تبعتوه.",
                           keyboard([button("🚀 أيوه، افتحها", "a:ap:open!", GREEN)], [button("🔙 لا", "a:ap"), PANEL]))
                return
            if action in ("open!", "close"):
                await db.set_option("apply_open", int(action == "open!"))
                note = "🟢 اتفتحت لكل المشتركين" if action == "open!" else "🔒 اتقفلت على المشتركين"
            elif action == "clear":
                await db.clear_testers()
                note = "🗑 حسابات التجربة اتشالت"
            await ack(query, note)
            await show(query, bot, *await admin_list(db))
            return
        r = await db.apply_request(int(raw_id))
        if r is None or r["status"] == "draft":
            await ack(query, "الطلب ده مش موجود.", alert=True)
            await show(query, bot, *await admin_list(db))
            return
        number = r["id"]
        if action == "kit" and r["status"] in OPEN:
            await ack(query)
            try:
                await send_files(uid, r["data"]["cv"], bot)
            except TelegramAPIError as e:
                log.warning("the CV of request %s was not sent: %s", number, e)
                await bot.send_message(uid, "⚠️ ملف الـ CV موصلش. اطلب من العميل يبعته تاني.")
            await bot.send_message(uid, f"<pre>{escape(kit_text(r)[:3500])}</pre>", parse_mode="HTML",
                                   reply_markup=keyboard([button(f"📨 طلب #{number}", f"a:ap:card:{number}"), PANEL]))
            return
        if action in ("ask", "meet") and r["status"] in OPEN and not (action == "meet" and r["status"] == "new"):
            await db.wait_for(uid, f"apa:{action}:{number}")
            await ack(query)
            await show(query, bot, f"❓ اكتب سؤالك للعميل في طلب #{number}." if action == "ask" else
                       f"📅 اكتب تفاصيل الإنترفيو لطلب #{number} في رسالة، وهتوصل للعميل زي ما هي:\n\n"
                       "اليوم والساعة\nالعنوان أو اللينك\nاسم المسؤول\nالورق المطلوب\n\n"
                       f"<i>مواعيد العميل: {escape(value_of('slots', r['data']))} • {escape(value_of('place', r['data']))}</i>",
                       keyboard([button("❌ إلغاء", f"a:ap:card:{number}")]))
            return
        if action in ("sent", "unfit", "rejected", "closed"):
            old = ("new",) if action in ("sent", "unfit") else ("sent", "meeting")
            if await db.move_request(number, old, action):
                if action == "sent":
                    await db.mark_applied(r["user_id"], r["job_id"])
                words = {"sent": "📨 <b>الـ CV بتاعك اتبعت للشركة.</b> أول ما يردوا هنبلغك هنا.",
                         "unfit": "↩️ راجعنا الطلب ومبعتناهوش، لأن شروط الوظيفة أو بيانات التواصل مش مناسبة. جرّب وظيفة تانية.",
                         "rejected": "🙏 الشركة اعتذرت المرة دي. الجاية أحسن إن شاء الله.",
                         "closed": "🔕 قفلنا متابعة الطلب ده. جرّب وظيفة تانية."}[action]
                told = await tell(r["user_id"], f"{words}\n\n{about_job(r)}", bot, [FRONT, HOME])
                note = "✅ اتسجل، والعميل اتبلّغ" if told else "✅ اتسجل، بس الرسالة موصلتش للعميل"
            else:
                note = "حالة الطلب اتغيرت قبل كده."
        await ack(query, note)
        await show(query, bot, *admin_card(await db.apply_request(number)))

    # ---- the user ----

    @router.message(Waiting("ap"))
    async def detail(message: Message, db: Database, waiting: str):
        uid, step = message.from_user.id, waiting.split(":")[1]
        data = await db.apply_profile(uid) or {}
        wrong = None
        text = " ".join((message.text or "").split())
        if step == "cv":
            file = file_of(message)
            if not file or file["kind"] != "document" or not re.search(r"\.(pdf|docx?)$", file["name"], re.I):
                wrong = "ابعت الـ CV كملف PDF أو Word."
            else:
                value = [file]
                data.update(await read_cv(message.bot, file["id"]))
        elif step in CHOICES or not text:
            wrong = "اختار من الزراير 👇" if step in CHOICES else "اكتب الإجابة في رسالة نص."
        elif step in ("name", "phone"):
            value, wrong = read(step, text)
        elif len(text) > 200:
            wrong = "طويلة شوية. خليها أقل من 200 حرف."
        else:
            value = text
        if wrong:
            view = await question(uid, step, data, db)
            await answer(message, (f"⚠️ {wrong}\n\n{view[0]}", view[1]))
            return
        data[step] = value
        await db.save_apply_profile(uid, data)
        await answer(message, await after(uid, step, data, db))

    @router.message(Waiting("apm"))
    async def new_text(message: Message, db: Database, waiting: str):
        uid, number = message.from_user.id, int(waiting.split(":")[1])
        text, r = (message.text or "").strip(), await db.apply_request(number)
        if r is None or r["user_id"] != uid or r["status"] != "draft":
            await db.wait_for(uid, None)
            await answer(message, await front(uid, db))
        elif not text or len(text) > LONGEST:
            await message.answer(f"اكتب الرسالة نص، أقل من {LONGEST} حرف.", reply_markup=keyboard([button("❌ إلغاء", f"ap:my:{number}")]))
        else:
            await db.wait_for(uid, None)
            await db.set_request_text(number, text)
            await answer(message, draft_card(await db.apply_request(number)))

    @router.message(Waiting("apq"))
    async def reply_to_team(message: Message, bot: Bot, db: Database, settings: Settings, waiting: str):
        uid, number = message.from_user.id, int(waiting.split(":")[1])
        await db.wait_for(uid, None)
        r = await db.apply_request(number)
        if r is None or r["user_id"] != uid or r["status"] not in OPEN:
            await answer(message, await front(uid, db))
            return
        await tell_all(bot, settings, f"💬 <b>رد العميل في طلب تقديم #{number}</b>\n{about_job(r)}", keyboard([button("📨 افتح الطلب", f"a:ap:card:{number}", BLUE)]))
        for admin_id in settings.admin_ids:
            try:
                await bot.copy_message(admin_id, uid, message.message_id)
            except TelegramAPIError as e:
                log.warning("could not message admin %s: %s", admin_id, e)
        await message.answer("✅ ردك وصل للفريق.", reply_markup=keyboard([FRONT, HOME]))

    @router.callback_query(F.data.regexp(r"^ap:(my|cancel|yes|no|reply):\d{1,18}$"))
    async def own_request(query: CallbackQuery, bot: Bot, db: Database, settings: Settings):
        """Works also after the feature is closed: these requests are already on their way."""
        uid = query.from_user.id
        _, action, raw_id = query.data.split(":")
        await db.user(uid)
        await db.wait_for(uid, None)
        r = await db.apply_request(int(raw_id))
        if r is None or r["user_id"] != uid:
            await ack(query, "الطلب ده مش موجود.", alert=True)
            return
        number, note = r["id"], None
        if action == "cancel":
            done = await db.move_request(number, ("new",), "cancelled")
            note = "❌ الطلب اتلغى" if done else "الطلب اتبعت خلاص، فمينفعش يتلغى."
            if done:
                await tell_all(bot, settings, f"❌ العميل لغى طلب تقديم #{number}. متبعتوش.", keyboard([button("📨 التقديم للشركات", "a:ap"), PANEL]))
        elif action in ("yes", "no") and r["status"] == "meeting" and await db.set_coming(number, action == "yes"):
            await tell_all(bot, settings, ("✅ العميل هيحضر الإنترفيو" if action == "yes" else "❌ العميل مش هيقدر يحضر الإنترفيو")
                           + f" في طلب #{number}\n{about_job(r)}", keyboard([button("📨 افتح الطلب", f"a:ap:card:{number}", BLUE)]))
            note = "✅ تمام، بالتوفيق!" if action == "yes" else None
        if action == "reply" and r["status"] in OPEN or action == "no" and r["status"] == "meeting":
            await db.wait_for(uid, f"apq:{number}")
            await ack(query)
            await bot.send_message(uid, "✍️ اكتب ردك في رسالة واحدة." if action == "reply" else "📅 اكتب المواعيد اللي تناسبك، وهنحاول نغيّر الميعاد.",
                                   reply_markup=keyboard([button("❌ إلغاء", "ap")]))
            return
        await ack(query, note)
        r = await db.apply_request(number)
        await show(query, bot, *(draft_card(r) if r["status"] == "draft" else my_request(r)))

    @router.callback_query(F.data.regexp(r"^ap(:|$)"))
    async def press(query: CallbackQuery, bot: Bot, db: Database, settings: Settings):
        uid = query.from_user.id
        _, action, arg, extra = [*query.data.split(":"), "", "", ""][:4]
        await db.user(uid)
        await db.wait_for(uid, None)
        if not await db.can_apply(uid):
            await ack(query, "الميزة دي لسه مش مفتوحة. هنبلغك أول ما تشتغل.", alert=True)
            return
        data, note = await db.apply_profile(uid) or {}, None
        if action in ("job", "text", "send") and arg.isdecimal() and len(arg) < 19:
            if action == "job":  # pressed under a job, which stays in the chat
                job = await db.public_job(int(arg), uid)
                target = job and reach(job["contacts"])
                if not target:
                    await ack(query, "الوظيفة دي مش متاحة للتقديم من هنا دلوقتي.", alert=True)
                    return
                await ack(query)
                if ready(data):
                    r = await db.apply_request(await db.draft_request(uid, int(arg), target, first_message(data, short_title(job["body"]))))
                    view = draft_card(r) if r["status"] == "draft" else my_request(r)
                else:
                    view = await front(uid, db)
                    view = f"قبل أول تقديم، محتاجين بياناتك مرة واحدة. وبعدها ارجع دوس على الوظيفة.\n\n{view[0]}", view[1]
                await bot.send_message(uid, view[0], reply_markup=view[1], parse_mode="HTML")
                return
            r = await db.apply_request(int(arg))
            if r is None or r["user_id"] != uid:
                view = await front(uid, db)
            elif r["status"] != "draft":
                view = my_request(r)
            elif action == "text":
                await db.wait_for(uid, f"apm:{arg}")
                view = (f"✏️ انسخ الرسالة وعدّل فيها، وابعتها هنا:\n\n<code>{escape(r['message'])}</code>", keyboard([button("❌ إلغاء", f"ap:my:{arg}")]))
            elif not ready(data):
                view = review(data) if data and not missing(data) else await front(uid, db)
            else:
                result = await db.place_request(r["id"], data, PER_DAY)
                if result == "ok":
                    r = await db.apply_request(r["id"])
                    view = ("✅ <b>طلبك وصل للفريق</b>\n\nهنراجعه ونبعته للشركة، وهيوصلك هنا أول ما يتبعت.\n\n"
                            "⚠️ متدفعش فلوس لأي حد مقابل وظيفة أو إنترفيو.", keyboard([button("💼 وظيفة تانية", "ap:jobs", BLUE)], [FRONT, HOME]))
                    text, markup = admin_card(r)
                    await tell_all(bot, settings, f"🔔 <b>طلب تقديم جديد</b>\n\n{text}", markup)
                else:
                    await ack(query, f"وصلت لـ {PER_DAY} طلبات النهارده. كمّل بكرة." if result == "limit" else "الوظيفة دي مبقتش متاحة.", alert=True)
                    return
        elif action == "go":
            view = await question(uid, missing(data)[0], data, db) if missing(data) else review(data)
        elif action == "me":
            view = review(data) if data and not missing(data) else await front(uid, db)
        elif action == "q" and arg in ASK:
            view = await question(uid, arg, data, db)
        elif action == "keep" and arg in ASK and (data.get(arg) or arg in OPTIONAL):
            view = await after(uid, arg, data, db)
        elif action == "set" and extra in CHOICES.get(arg, {}):
            data[arg] = extra
            await db.save_apply_profile(uid, data)
            view = await after(uid, arg, data, db)
        elif action == "pick" and re.fullmatch(r"d[0-5]|t[0-2]", arg):
            pick = data.setdefault("pick", {})
            pick[arg[0]] = sorted({*(pick.get(arg[0]) or [])} ^ {int(arg[1])})
            await db.save_apply_profile(uid, data)
            view = await question(uid, "slots", data, db)
        elif action == "picked":
            data["slots"] = slots_text(data.get("pick") or {})
            await db.save_apply_profile(uid, data)
            view = await after(uid, "slots", data, db)
        elif action == "mycv" and (order := await db.finished_cv(uid)):
            data["cv"] = order["files"]
            data.update({s: order["data"][s] for s in ("name", "phone") if order["data"].get(s)})
            await db.save_apply_profile(uid, data)
            view = await after(uid, "cv", data, db)
        elif action == "agree" and data and not missing(data):
            data["agreed"] = data.get("agreed") or datetime.now(timezone.utc).isoformat(timespec="seconds")
            await db.save_apply_profile(uid, data)
            note, view = "✅ بياناتك اتحفظت", await front(uid, db)
        elif action == "wipe":
            view = ("🗑 نمسح بياناتك والـ CV؟\n\nالطلبات اللي لسه متبعتتش هتتلغي.",
                    keyboard([button("🗑 أيوه، امسحها", "ap:wipe!", RED)], [button("🔙 لا", "ap:me")]))
        elif action == "wipe!":
            await db.wipe_apply_profile(uid)
            note, view = "🗑 اتمسحت", await front(uid, db)
        elif action == "jobs" and ready(data):
            view = await job_picker(uid, db)
        else:
            view = await front(uid, db)
        await ack(query, note)
        await show(query, bot, *view)

    return router
