"""Builds a CV step by step in the chat. The answers are free; the files are paid for from the wallet.

The step and the answers live in the database, so a user can leave and come back. Work and studies are lists:
their questions are sub-steps ("jobs.company") that fill data["draft"] until the entry is complete."""
import asyncio
import logging
import re
from html import escape

from aiogram import Bot, F, Router
from aiogram.filters import BaseFilter, Command
from aiogram.types import BufferedInputFile, CallbackQuery, Message

from .cvfile import MILITARY, contacts_of, files, lines_of
from .db import Database
from .screens import BLUE, GREEN, RED, View, button, keyboard, rows_of
from .telegram import ack, show

log = logging.getLogger(__name__)
PRICE = 100  # Egyptian pounds
STEPS = ["lang", "name", "title", "phone", "email", "city", "link", "birth", "military", "jobs", "edu", "skills", "langs",
         "courses", "summary"]
PARTS = {"jobs": ["title", "company", "dates", "duties"], "edu": ["degree", "school", "year"]}
OPTIONAL = {"email", "link", "birth", "military", "courses", "summary", "langs", "jobs.duties"}
LISTS = {"skills": 25, "langs": 8, "courses": 12, "jobs.duties": 8}  # answers that become lists, and their longest
MOST = {"jobs": 8, "edu": 4}
LENGTH = {"summary": 700, "jobs.duties": 1200, "skills": 700, "courses": 700}
NAMES = {"lang": "لغة الـ CV", "name": "الاسم", "title": "المسمى الوظيفي", "phone": "الموبايل", "email": "الإيميل",
         "city": "المكان", "link": "لينكد إن", "birth": "السن", "military": "التجنيد", "jobs": "الخبرة", "edu": "المؤهل",
         "skills": "المهارات", "langs": "اللغات", "courses": "الدورات", "summary": "الملخص"}
# step: (question, example in an Arabic CV, example in an English CV)
ASK = {
    "name": ("👤 اسمك بالكامل إيه؟", "أحمد محمود السيد", "Ahmed Mahmoud Elsayed"),
    "title": ("💼 إيه الوظيفة اللي بتقدّم عليها؟\nاكتبها زي ما بتتكتب في الإعلانات، لأن برامج الشركات بتدوّر بيها.",
              "محاسب تكاليف", "Cost Accountant"),
    "phone": ("📱 رقم موبايلك؟", "01012345678", "01012345678"),
    "email": ("📧 الإيميل بتاعك؟", "ahmed.mahmoud@gmail.com", "ahmed.mahmoud@gmail.com"),
    "city": ("📍 ساكن فين؟ المحافظة والمنطقة كفاية.", "القاهرة - مدينة نصر", "Nasr City, Cairo"),
    "link": ("🔗 عندك لينك لينكد إن أو معرض أعمال؟", "linkedin.com/in/ahmed", "linkedin.com/in/ahmed"),
    "birth": ("🎂 سنك أو تاريخ ميلادك؟", "28 سنة", "28 years"),
    "jobs.title": ("💼 اسم الوظيفة في الشغل ده؟", "محاسب", "Accountant"),
    "jobs.company": ("🏢 اسم الشركة أو المكان؟", "شركة النور للصناعات", "Al Nour Industries"),
    "jobs.dates": ("📅 اشتغلت من إمتى لإمتى؟", "2021 - حتى الآن", "2021 - Present"),
    "jobs.duties": ("📝 كنت بتعمل إيه في الشغل ده؟\nكل مهمة في سطر، ولو فيه رقم اكتبه، لأن الأرقام بتفرق مع الشركات.",
                    "إعداد تقارير التكاليف الشهرية\nتقليل وقت الإقفال من 10 أيام لـ 5",
                    "Prepared monthly cost reports\nCut closing time from 10 days to 5"),
    "edu.degree": ("🎓 المؤهل والتخصص؟", "بكالوريوس تجارة - محاسبة", "BSc in Commerce, Accounting"),
    "edu.school": ("🏫 الجامعة أو المعهد أو المدرسة؟", "جامعة عين شمس", "Ain Shams University"),
    "edu.year": ("📅 سنة التخرج؟", "2018", "2018"),
    "skills": ("🛠 مهاراتك إيه؟\nافصل بينهم بفاصلة أو سطر. اكتب 5 على الأقل، واستخدم نفس كلام الإعلانات اللي بتقدّم عليها.",
               "Excel، SAP، محاسبة تكاليف، تحليل مالي", "Excel, SAP, Cost Accounting, Financial Analysis"),
    "langs": ("🌍 اللغات ومستواك فيها؟", "العربية: لغة أم، الإنجليزية: جيد جدًا", "Arabic: native, English: very good"),
    "courses": ("📜 عندك دورات أو شهادات؟ كل واحدة في سطر.", "ICDL - 2020", "ICDL - 2020"),
    "summary": ("✨ آخر حاجة: سطرين عن نفسك في أول الـ CV.\nلو عدّيتها، هنكتب ملخص بسيط من إجاباتك.",
                "محاسب تكاليف خبرة 5 سنين في المصانع، بجهّز التقارير الشهرية وبشتغل على SAP.",
                "Cost accountant with 5 years in manufacturing. Prepares monthly reports and works on SAP."),
}
_ARABIC = re.compile(r"[\u0620-\u064a]")
_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")


class Waiting(BaseFilter):
    """The bot asked this user something and waits for the answer. Commands are never answers."""

    def __init__(self, what: str):
        self.what = what

    async def __call__(self, message: Message, db: Database) -> bool | dict:
        if message.from_user is None or (message.text or "").startswith("/"):
            return False
        waiting = await db.waiting(message.from_user.id)
        return {"waiting": waiting} if waiting and waiting.split(":")[0] == self.what else False


# ---- answers ----

def read(step: str, text: str, lang: str) -> tuple[object, str | None]:
    """(the answer as it is stored, None) or (None, what is wrong with it)."""
    text = re.sub("[\u200e\u200f\u202a-\u202e\u2066-\u2069]", "", text).strip()
    if step in ("lang", "military", "jobs", "edu") or not text:
        return None, "اختار من الزراير 👇"
    if len(text) > LENGTH.get(step, 100):
        return None, f"طويلة شوية. خليها أقل من {LENGTH.get(step, 100)} حرف."
    if lang == "en" and _ARABIC.search(text):
        return None, "الـ CV ده بالإنجليزي، فاكتب الإجابة بالإنجليزي. أو خليه عربي من الزرار 👇"
    if step in LISTS:
        breaks = r"\n" if step in ("jobs.duties", "courses") else r"[\n,،;؛]|\s[-–]\s" if step == "skills" else r"[\n,،;؛]"
        found = [re.sub(r"^\s*(?:[-–•*·]+|\d+[.)\-])\s+", "", part).strip(" .،,") for part in re.split(breaks, text)]
        found = list(dict.fromkeys(part for part in found if part))
        return (found[:LISTS[step]], None) if found else (None, "مش واضحة. اكتبها زي المثال.")
    text = " ".join(text.split())
    if step == "phone":
        number = re.sub(r"[^\d+]", "", text.translate(_DIGITS))
        return (number, None) if re.fullmatch(r"\+?\d{8,15}", number) else (None, "الرقم مش مظبوط. اكتبه زي 01012345678")
    if step == "email" and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[A-Za-z]{2,}", text):
        return None, "الإيميل مش مظبوط. اكتبه زي name@gmail.com"
    if step == "name" and len(text.split()) < 2:
        return None, "اكتب اسمك كامل، على الأقل اسمين."
    return text, None


def after(step: str, data: dict) -> str:
    group, _, part = step.partition(".")
    if part:
        rest = PARTS[group][PARTS[group].index(part) + 1:]
        return f"{group}.{rest[0]}" if rest else group
    if data.get("done") or step == STEPS[-1]:
        return "review"
    return STEPS[STEPS.index(step) + 1]


def before(step: str, data: dict) -> str:
    group, _, part = step.partition(".")
    if part:
        index = PARTS[group].index(part)
        return f"{group}.{PARTS[group][index - 1]}" if index else group
    if data.get("done"):
        return "review"
    return STEPS[max(0, STEPS.index(step) - 1)]


def store(step: str, value, data: dict) -> None:
    group, _, part = step.partition(".")
    if not part:
        data[step] = value
        return
    data.setdefault("draft", {})[part] = value
    if part == PARTS[group][-1]:
        # The newest entry comes first, the order employers and their programs expect.
        data[group] = [data.pop("draft"), *(data.get(group) or [])]


def missing(data: dict) -> list[str]:
    """What keeps the CV from being made."""
    empty = [NAMES[s] for s in STEPS if s not in OPTIONAL and s != "jobs" and not data.get(s)]
    if data.get("lang") == "en":
        for step in STEPS:
            if step not in ("lang", "military") and _ARABIC.search(str(data.get(step) or "")):
                empty.append(f"{NAMES[step]} (لسه مكتوب بالعربي)")
    return empty


def advice(data: dict) -> list[str]:
    """What would make the CV pass the companies' programs better."""
    tips = []
    if len(data.get("skills") or []) < 5:
        tips.append("زوّد المهارات لـ 5 على الأقل")
    if any(not j.get("duties") for j in data.get("jobs") or []):
        tips.append("فيه شغل من غير مهام، والمهام أهم جزء")
    elif data.get("jobs") and not re.search(r"\d|[٠-٩]", str([j["duties"] for j in data["jobs"]])):
        tips.append("حط رقم أو اتنين في مهامك، زي «خدمة 50 عميل يوميًا»")
    if not data.get("email"):
        tips.append("ضيف إيميل، شركات كتير بترد عليه")
    return tips


# ---- screens ----

def intro(cv: dict | None) -> View:
    text = (
        "<b>📄 اعمل CV احترافي</b>\n\n"
        "جاوب على أسئلة بسيطة، والبوت يرتبلك الـ CV بنظام ATS، يعني برامج الشركات اللي بتفرز السير الذاتية تقدر تقراه.\n\n"
        "✅ ملف PDF جاهز للإرسال\n"
        "✅ ملف Word تعدّل فيه براحتك\n"
        "✅ عربي أو إنجليزي\n"
        "✅ تعديلات مجانية 7 أيام\n\n"
        f"<b>السعر: {PRICE} جنيه</b>، وبتدفع بعد ما تخلص كل الأسئلة وتراجعها.\n\n"
        "<i>بياناتك بتتستخدم في عمل السيرة الذاتية بس، وتقدر تمسحها من البوت في أي وقت.</i>"
    )
    if cv is None:
        return text, keyboard([button("🚀 يلا نبدأ", "mk:go", GREEN)], [button("🏠 الرئيسية", "home")])
    if cv["data"].get("done"):
        go = button("👁 راجع الـ CV بتاعك", "mk:go", GREEN)
    else:
        go = button("▶️ كمّل من مكان ما وقفت", "mk:go", GREEN)
    return text, keyboard([go], [button("🆕 ابدأ من الأول", "mk:new"), button("🏠 الرئيسية", "home")])


def head(step: str, data: dict) -> str:
    group = step.partition(".")[0]
    if data.get("done"):
        return f"<b>✏️ تعديل: {NAMES[group]}</b>\n\n"
    at = STEPS.index(group) + 1
    filled = round(at / len(STEPS) * 10)
    return f"<b>الخطوة {at} من {len(STEPS)}</b>\n{'🟩' * filled}{'⬜' * (10 - filled)}\n\n"


def question(step: str, data: dict) -> View:
    if step == "review":
        return review(data, False)
    top = head(step, data)
    nav = [button("🔙 رجوع", f"mk:back:{step}")] if step != "lang" or data.get("done") else []
    nav.append(button("🏠 أكمل بعدين", "home"))
    if step == "lang":
        return top + (
            "🌐 الـ CV يبقى بأنهي لغة؟\n\n"
            "الإنجليزي أحسن للشركات الكبيرة والأجنبية، وساعتها هتكتب إجاباتك بالإنجليزي. البوت مبيترجمش."
        ), keyboard([button("🇪🇬 عربي", "mk:lang:ar", BLUE), button("🇬🇧 إنجليزي", "mk:lang:en", BLUE)], nav)
    if step == "military":
        choices = [button(names[0], f"mk:mil:{key}", BLUE) for key, names in MILITARY.items()]
        return top + "🎖 موقفك من التجنيد؟", keyboard(choices, [button("⏭ مش محتاج أكتبه", f"mk:skip:{step}")], nav)
    if step in PARTS:
        return group_screen(step, data, top, nav)
    text, arabic, english = ASK[step]
    example = english if data["lang"] == "en" else arabic
    old = None if "." in step else data.get(step)
    shown = f"\n\nالمكتوب دلوقتي:\n<b>{escape('، '.join(old) if isinstance(old, list) else old)}</b>" if old else ""
    skip = []
    if old:
        skip = [button("⏭ سيبه زي ما هو", f"mk:keep:{step}")]
    if step in OPTIONAL:
        skip.append(button("🗑 شيله" if old else "⏭ تخطّي", f"mk:skip:{step}"))
    return (f"{top}{text}\n\n<i>مثال:</i>\n<i>{escape(example)}</i>{shown}\n\n✍️ اكتب الإجابة في رسالة.",
            keyboard(skip, nav))


def group_screen(step: str, data: dict, top: str, nav: list) -> View:
    entries = data.get(step) or []
    jobs = step == "jobs"
    lines = [f"{i}. <b>{escape(e['title' if jobs else 'degree'])}</b>\n{escape(e['company' if jobs else 'school'])} • "
             f"{escape(e['dates' if jobs else 'year'])}" for i, e in enumerate(entries, 1)]
    if entries:
        text = ("💼 خبراتك:" if jobs else "🎓 مؤهلاتك:") + "\n\n" + "\n\n".join(lines)
    elif jobs:
        text = "💼 اشتغلت قبل كده؟\n\nابدأ من الأقدم للأحدث، لأن آخر شغل تضيفه بيبقى أول واحد في الـ CV. والتدريب محسوب."
    else:
        text = "🎓 ضيف مؤهلك الدراسي."
    add = [button(("📝 ضيف شغل تاني" if jobs else "📝 ضيف مؤهل تاني") if entries else
                  ("📝 أيوه، أضيف شغل" if jobs else "📝 ضيف المؤهل"), f"mk:add:{step}", None if entries else BLUE)]
    remove = [button(f"🗑 شيل {i}", f"mk:del:{step}:{i - 1}") for i in range(1, len(entries) + 1)]
    go = [button("➡️ كمّل" if entries else "⏭ لسه مشتغلتش", f"mk:next:{step}", GREEN if entries else None)] if entries or jobs else []
    return top + text, keyboard(add if len(entries) < MOST[step] else [], go, *rows_of(remove, 3), nav)


def preview(data: dict, limit: int = 3000) -> str:
    out = [f"<b>{escape(data['name'])}</b>", escape(data["title"]), escape(contacts_of(data))]
    marks = {"head": "\n<b>▪️ {}</b>", "strong": "<b>{}</b>", "soft": "<i>{}</i>", "text": "{}", "bullet": "• {}"}
    size = 0
    for kind, line in lines_of(data):
        size += len(line) + 10
        if size > limit:
            out.append("\n<i>... والباقي هيظهر في الملف.</i>")
            break
        out.append(marks[kind].format(escape(line)))
    return "\n".join(out)


def review(data: dict, paid: bool) -> View:
    edit, wipe = button("✏️ عدّل", "mk:edit"), button("🗑 امسحه", "mk:wipe")
    if lacks := missing(data):
        return ("<b>📄 فاضل حاجة بسيطة</b>\n\nكمّل دول من «عدّل»:\n" + "\n".join(f"• {x}" for x in lacks),
                keyboard([button("✏️ عدّل", "mk:edit", BLUE)], [button("🏠 الرئيسية", "home")]))
    tips = advice(data)
    text = "<b>📄 راجع الـ CV قبل التنفيذ</b>\n━━━━━━━━━━\n" + preview(data) + "\n━━━━━━━━━━"
    if tips:
        text += "\n\n💡 <b>عشان يبقى أقوى:</b>\n" + "\n".join(f"• {t}" for t in tips)
    text += ("\n\n✅ مدفوع. أي تعديل خلال 7 أيام مجاني." if paid
             else "\n\nالاسم هيثبت بعد الدفع، فاتأكد إنه مكتوب صح.")
    go = button("📥 ابعتلي الملفات", "mk:make", GREEN) if paid else button(f"🚀 نفّذ الـ CV ({PRICE} ج)", "mk:make", GREEN)
    return text, keyboard([go], [edit, wipe], [button("🏠 الرئيسية", "home")])


def edit_menu() -> View:
    return "<b>✏️ عايز تعدّل إيه؟</b>", keyboard(
        *rows_of([button(NAMES[s], f"mk:edit:{s}") for s in STEPS], 3), [button("🔙 رجوع للمراجعة", "mk:go"), button("🏠 الرئيسية", "home")])


async def pay_screen(user_id: int, db: Database) -> View:
    """After every question is answered: pay, or charge the wallet first."""
    balance = await db.balance(user_id)
    if balance >= PRICE:
        return (
            f"<b>💳 تأكيد الدفع</b>\n\nسعر السيرة الذاتية: {PRICE} ج\nرصيدك: {balance} ج\nهيتبقى: {balance - PRICE} ج",
            keyboard([button(f"✅ ادفع {PRICE} ج واستلم", "mk:buy", GREEN)], [button("🔙 رجوع", "mk:go"), button("🏠 الرئيسية", "home")]),
        )
    return (
        "<b>🎉 الـ CV بتاعك جاهز!</b>\n\n"
        f"السعر: {PRICE} ج\nرصيدك: {balance} ج\n\n"
        "اشحن رصيدك، وبعدها هتستلم ملف PDF وملف Word على طول. إجاباتك محفوظة.",
        keyboard([button("⚡ اشحن رصيدك", "pay:top", GREEN)], [button("🔙 رجوع", "mk:go"), button("🏠 الرئيسية", "home")]),
    )


# ---- the flow ----

async def ask(user_id: int, step: str, data: dict, db: Database) -> View:
    """Move to a step, and wait for its answer when it is a typed one."""
    if step == "review":
        data["done"] = True
        data.pop("draft", None)
    await db.save_cv(user_id, step, data)
    await db.wait_for(user_id, "cv" if step in ASK else None)
    if step == "review":
        return review(data, (await db.cv(user_id))["paid"])
    return question(step, data)


async def current(user_id: int, db: Database) -> View:
    cv = await db.cv(user_id)
    return await ask(user_id, cv["step"], cv["data"], db) if cv else await ask(user_id, "lang", {}, db)


async def deliver(user_id: int, bot: Bot, db: Database) -> str | None:
    """Make the files, take the price if this CV is not paid yet, send. Returns what went wrong, if anything.

    The files come first: a CV that cannot be made costs nothing. If sending fails, asking again is free."""
    cv = await db.cv(user_id)
    if cv is None or missing(cv["data"]):
        return "الـ CV ناقصه بيانات."
    made = await asyncio.to_thread(files, cv["data"])
    if not await db.buy_cv(user_id, PRICE):
        return "رصيدك مش كفاية."
    for name, content in made:
        await bot.send_document(user_id, BufferedInputFile(content, name))
    await bot.send_message(
        user_id,
        "<b>🎉 الـ CV بتاعك وصل</b>\n\n"
        "📎 <b>PDF</b>: ابعته على الواتساب والإيميل.\n"
        "📎 <b>Word</b>: ارفعه على مواقع التوظيف، وتقدر تعدّل فيه.\n\n"
        "💡 قبل كل تقديم، زوّد في المهارات الكلام المكتوب في الإعلان نفسه، لو بتعرفه فعلًا.\n\n"
        "التعديل من هنا مجاني 7 أيام.",
        reply_markup=keyboard([button("✏️ عدّل الـ CV", "mk:go", BLUE)], [button("🆕 أحدث الوظايف", "latest"), button("🏠 الرئيسية", "home")]),
        parse_mode="HTML",
    )
    return None


def build_cv_router() -> Router:
    router = Router()
    router.message.filter(F.chat.type == "private")

    @router.message(Command("cv"))
    async def start(message: Message, db: Database):
        await db.user(message.from_user.id)
        text, markup = intro(await db.cv(message.from_user.id))
        await message.answer(text, reply_markup=markup, parse_mode="HTML")

    @router.message(Waiting("cv"))
    async def answer(message: Message, db: Database):
        uid = message.from_user.id
        cv = await db.cv(uid)
        if cv is None or cv["step"] not in ASK:
            text, markup = await current(uid, db)
        else:
            step, data = cv["step"], cv["data"]
            value, wrong = read(step, message.text, data["lang"]) if message.text else (None, "محتاج الإجابة كتابة، مش صورة ولا ملف.")
            if wrong:
                text, markup = question(step, data)
                text = f"⚠️ {wrong}\n\n{text}"
                if data["lang"] == "en" and _ARABIC.search(message.text or ""):
                    markup = keyboard([button("🇪🇬 خليه CV عربي", "mk:lang:ar", BLUE)], *markup.inline_keyboard)
            else:
                store(step, value, data)
                text, markup = await ask(uid, after(step, data), data, db)
        await message.answer(text, reply_markup=markup, parse_mode="HTML")

    @router.callback_query(F.data == "mk:buy")
    async def buy(query: CallbackQuery, bot: Bot, db: Database):
        await ack(query, "⏳ بنجهّز الـ CV...")
        await show(query, bot, "⏳ بنجهّز الـ CV بتاعك...")  # takes the button away
        try:
            wrong = await deliver(query.from_user.id, bot, db)
        except Exception:
            log.exception("a CV could not be made or sent")
            wrong = "حصلت مشكلة عندنا. لو اتخصم منك، دوس «ابعتلي الملفات» تاني ومش هتدفع مرتين."
        if wrong:
            await show(query, bot, f"⚠️ {wrong}", keyboard([button("🔙 رجوع", "mk:go"), button("🏠 الرئيسية", "home")]))
        else:
            await show(query, bot, "✅ اتبعت.", keyboard([button("🏠 الرئيسية", "home")]))

    @router.callback_query(F.data.regexp(r"^mk(:|$)"))
    async def press(query: CallbackQuery, bot: Bot, db: Database):
        uid = query.from_user.id
        await db.user(uid)
        _, action, arg, extra = [*query.data.split(":"), "", "", ""][:4]
        cv = await db.cv(uid)
        note = None
        if cv is None and action not in ("", "go", "new"):
            await ack(query, "ابدأ الـ CV من الأول.")
            await show(query, bot, *intro(None))
            return
        step, data = (cv["step"], cv["data"]) if cv else ("lang", {})
        # Buttons of an older question must not answer the one on the screen now.
        if action in ("skip", "keep", "back", "next", "add", "del") and arg != step or action == "mil" and step != "military":
            action = "go"

        if action == "make" and cv["paid"] and not missing(data):
            await buy(query, bot, db)
            return
        if action == "":
            await db.wait_for(uid, None)
            view = intro(cv)
        elif action == "go":
            view = await current(uid, db)
        elif action in ("new", "wipe") and cv and arg != "yes":
            view = ("<b>🗑 نمسح إجاباتك؟</b>\n\nالـ CV الحالي هيتمسح من البوت، والملفات اللي استلمتها هتفضل معاك. "
                    f"أي CV جديد بيتحسب بـ {PRICE} ج.",
                    keyboard([button("🗑 أيوه، امسح", f"mk:{action}:yes", RED)], [button("🔙 لا، ارجع", "mk:go"), button("🏠 الرئيسية", "home")]))
        elif action in ("new", "wipe"):
            await db.delete_cv(uid)
            await db.wait_for(uid, None)
            view = await ask(uid, "lang", {}, db) if action == "new" else intro(None)
            note = "🗑 اتمسح" if action == "wipe" else None
        elif action == "lang" and arg in ("ar", "en"):
            data["lang"] = arg
            view = await ask(uid, after(step, data) if step == "lang" else step, data, db)
        elif action == "mil" and arg in MILITARY:
            store("military", arg, data)
            view = await ask(uid, after(step, data), data, db)
        elif action == "skip" and step in OPTIONAL:
            store(step, None, data)
            view = await ask(uid, after(step, data), data, db)
        elif action == "keep" and data.get(step):
            view = await ask(uid, after(step, data), data, db)
        elif action == "back":
            if step in (f"{g}.{parts[0]}" for g, parts in PARTS.items()):
                data.pop("draft", None)
            view = await ask(uid, before(step, data), data, db)
        elif action == "add" and step in PARTS and len(data.get(step) or []) < MOST[step]:
            data["draft"] = {}
            view = await ask(uid, f"{step}.{PARTS[step][0]}", data, db)
        elif action == "del" and extra.isdecimal() and int(extra) < len(data.get(step) or []):
            data[step].pop(int(extra))
            view = await ask(uid, step, data, db)
        elif action == "next" and (step == "jobs" or data.get(step)):
            view = await ask(uid, after(step, data), data, db)
        elif action == "edit" and data.get("done"):
            data.pop("draft", None)
            view = await ask(uid, arg, data, db) if arg in STEPS else edit_menu()
        elif action == "make" and data.get("done") and not missing(data):
            view = await pay_screen(uid, db)
        else:
            view = await current(uid, db)
        await ack(query, note)
        await show(query, bot, *view)

    return router
