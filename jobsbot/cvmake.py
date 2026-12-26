"""Orders of a CV, which the admin writes by hand (orders.py). The bot asks step by step and takes the files the
user has; the order is paid from the wallet once everything is answered.

The step and the answers live in the database, so a user can leave and come back. Work and studies are lists:
their questions are sub-steps ("jobs.company") that fill data["draft"] until the entry is complete."""
import re
from html import escape

from aiogram import Bot, F, Router
from aiogram.filters import BaseFilter, Command
from aiogram.types import CallbackQuery, Message

from .config import Settings
from .db import Database
from .screens import BLUE, GREEN, RED, View, button, keyboard, rows_of
from .telegram import ack, show

PRICES = {"ar": 99, "en": 99, "both": 199}  # Egyptian pounds
WAS = 250  # shown crossed out next to the price of one language
LANGS = {"ar": "عربي", "en": "إنجليزي", "both": "عربي + إنجليزي"}
STATUS = {"new": "⏳ في الانتظار", "working": "✍️ بيتكتب", "done": "✅ اتسلم", "cancelled": "↩️ اتلغى"}
STEPS = ["lang", "files", "name", "title", "phone", "email", "city", "link", "birth", "military", "jobs", "edu", "skills",
         "langs", "courses", "summary"]
PARTS = {"jobs": ["title", "company", "dates", "duties"], "edu": ["degree", "school", "year"]}
OPTIONAL = {"files", "email", "link", "birth", "military", "courses", "summary", "langs", "jobs.duties"}
IN_FILES = {"jobs", "edu", "skills", "langs", "courses"}  # an old CV may answer these
LISTS = {"skills": 25, "langs": 8, "courses": 12, "jobs.duties": 8}  # answers that become lists, and their longest
MOST = {"jobs": 8, "edu": 4, "files": 10}
LENGTH = {"summary": 700, "jobs.duties": 1200, "skills": 700, "courses": 700}
MILITARY = {"done": "أديت الخدمة", "exempt": "إعفاء", "postponed": "مؤجل"}
NAMES = {"lang": "لغة الـ CV", "files": "الملفات", "name": "الاسم", "title": "المسمى الوظيفي", "phone": "الموبايل",
         "email": "الإيميل", "city": "المكان", "link": "لينكد إن", "birth": "السن", "military": "التجنيد", "jobs": "الخبرة",
         "edu": "المؤهل", "skills": "المهارات", "langs": "اللغات", "courses": "الدورات", "summary": "نبذة عنك"}
HOME = button("🏠 الرئيسية", "home")
# step: (question, example)
ASK = {
    "name": ("👤 اسمك بالكامل إيه؟", "أحمد محمود السيد"),
    "title": ("💼 إيه الوظيفة اللي بتقدّم عليها؟", "محاسب تكاليف"),
    "phone": ("📱 رقم موبايلك؟ يفضل يكون عليه واتساب.", "01012345678"),
    "email": ("📧 الإيميل بتاعك؟", "ahmed.mahmoud@gmail.com"),
    "city": ("📍 ساكن فين؟ المحافظة والمنطقة كفاية.", "القاهرة - مدينة نصر"),
    "link": ("🔗 عندك لينك لينكد إن أو معرض أعمال؟", "linkedin.com/in/ahmed"),
    "birth": ("🎂 سنك أو تاريخ ميلادك؟", "28 سنة"),
    "jobs.title": ("💼 اسم الوظيفة في الشغل ده؟", "محاسب"),
    "jobs.company": ("🏢 اسم الشركة أو المكان؟", "شركة النور للصناعات"),
    "jobs.dates": ("📅 اشتغلت من إمتى لإمتى؟", "2021 - حتى الآن"),
    "jobs.duties": ("📝 كنت بتعمل إيه في الشغل ده؟\nكل مهمة في سطر، ولو فيه رقم اكتبه، لأن الأرقام بتفرق مع الشركات.",
                    "إعداد تقارير التكاليف الشهرية\nتقليل وقت الإقفال من 10 أيام لـ 5"),
    "edu.degree": ("🎓 المؤهل والتخصص؟", "بكالوريوس تجارة - محاسبة"),
    "edu.school": ("🏫 الجامعة أو المعهد أو المدرسة؟", "جامعة عين شمس"),
    "edu.year": ("📅 سنة التخرج؟", "2018"),
    "skills": ("🛠 مهاراتك إيه؟\nافصل بينهم بفاصلة أو سطر.", "Excel، SAP، محاسبة تكاليف، تحليل مالي"),
    "langs": ("🌍 اللغات ومستواك فيها؟", "العربية: لغة أم، الإنجليزية: جيد جدًا"),
    "courses": ("📜 عندك دورات أو شهادات؟ كل واحدة في سطر.", "ICDL - 2020"),
    "summary": ("✨ آخر حاجة: عايز تقولنا حاجة عن نفسك أو طلب معين في الـ CV؟",
                "عايز أركّز على خبرتي في المصانع"),
}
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

def read(step: str, text: str) -> tuple[object, str | None]:
    """(the answer as it is stored, None) or (None, what is wrong with it)."""
    text = re.sub("[\u200e\u200f\u202a-\u202e\u2066-\u2069]", "", text).strip()
    if step not in ASK or not text:
        return None, "اختار من الزراير 👇"
    if len(text) > LENGTH.get(step, 100):
        return None, f"طويلة شوية. خليها أقل من {LENGTH.get(step, 100)} حرف."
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
    data["infile"] = [s for s in data.get("infile") or [] if s != group]
    if not part:
        data[step] = value
        return
    data.setdefault("draft", {})[part] = value
    if part == PARTS[group][-1]:
        # The newest entry comes first, the order employers and their programs expect.
        data[group] = [data.pop("draft"), *(data.get(group) or [])]


def missing(data: dict) -> list[str]:
    """What keeps the order from being placed."""
    known = OPTIONAL | {"jobs"} | set(data.get("infile") or [] if data.get("files") else [])
    return [NAMES[s] for s in STEPS if s not in known and not data.get(s)]


def details(data: dict) -> list[tuple[str, list[str]]]:
    """[(heading, lines)] of everything the user answered, as plain text."""
    out = []
    for step in STEPS:
        value = data.get(step)
        if step in (data.get("infile") or []):
            lines = ["📎 موجودة في الملفات"]
        elif not value:
            lines = ["مفيش خبرة سابقة"] if step == "jobs" else []
        elif step == "lang":
            lines = [LANGS[value]]
        elif step == "files":
            lines = [f"{len(value)} ملف"]
        elif step == "military":
            lines = [MILITARY[value]]
        elif step == "jobs":
            lines = []
            for i, job in enumerate(value, 1):
                lines += [f"{i}) {job['title']} - {job['company']} ({job['dates']})", *(f"• {d}" for d in job.get("duties") or [])]
        elif step == "edu":
            lines = [f"{e['degree']} - {e['school']} ({e['year']})" for e in value]
        else:
            lines = [f"• {x}" for x in value] if step == "courses" else ["، ".join(value) if isinstance(value, list) else value]
        if lines:
            out.append((NAMES[step], lines))
    return out


def preview(data: dict, limit: int = 2800) -> str:
    out, size = [], 0
    for heading, lines in details(data):
        size += sum(len(line) + 8 for line in lines)
        if size > limit:
            out.append("<i>... والباقي محفوظ في الطلب.</i>")
            break
        text = "\n".join(map(escape, lines))
        out.append(f"<b>{heading}:</b>" + (" " if len(lines) == 1 else "\n") + text)
    return "\n".join(out)


# ---- screens ----

def intro(cv: dict | None, orders: list) -> View:
    text = (
        "<b>📄 الـ CV بتاعك أول انطباع عنك. خلّيه يتكلم صح!</b>\n\n"
        "سيبه على <b>فريق عمل متكامل</b> يكتبهولك باحتراف:\n\n"
        "👥 <b>فريق متخصص</b> بيراجع بياناتك ويكتب الـ CV بنفسه، مش قالب جاهز\n"
        "🎯 <b>متفصّل عليك</b> وعلى الوظيفة اللي بتقدّم عليها\n"
        "🤖 <b>بنظام ATS</b> اللي الشركات بتفرز بيه السير الذاتية\n"
        "🌍 <b>عربي أو إنجليزي</b> أو الاتنين\n\n"
        "جاوب على أسئلة بسيطة وابعت شهاداتك لو عندك، والباقي على الفريق.\n\n"
        f"<b>السعر: <s>{WAS}</s> {PRICES['ar']} جنيه</b>"
    )
    if orders:
        text += "\n\n<b>📦 طلباتك</b>\n" + "\n".join(
            f"طلب #{o['id']} • {LANGS[o['lang']]} • {STATUS[o['status']]}" for o in orders)
    if cv is None:
        return text, keyboard([button("🚀 اطلب الـ CV بتاعك دلوقتي" if not orders else "🆕 طلب جديد", "mk:go", GREEN)], [HOME])
    go = button("👁 راجع طلبك" if cv["data"].get("done") else "▶️ كمّل من مكان ما وقفت", "mk:go", GREEN)
    return text, keyboard([go], [button("🆕 ابدأ من الأول", "mk:new"), HOME])


def head(step: str, data: dict) -> str:
    group = step.partition(".")[0]
    if data.get("done"):
        return f"<b>✏️ تعديل: {NAMES[group]}</b>\n\n"
    at = STEPS.index(group) + 1
    filled = round(at / len(STEPS) * 10)
    return f"<b>الخطوة {at} من {len(STEPS)}</b>\n{'🟩' * filled}{'⬜' * (10 - filled)}\n\n"


def question(step: str, data: dict) -> View:
    top = head(step, data)
    nav = [button("🔙 رجوع", f"mk:back:{step}")] if step != "lang" or data.get("done") else []
    nav.append(button("🏠 أكمل بعدين", "home"))
    if step == "lang":
        return top + "🌐 عايز الـ CV يطلع بأنهي لغة؟\n\n<i>إجاباتك اكتبها باللغة اللي تريحك، والفريق هيظبطها.</i>", keyboard(
            [button(f"🇪🇬 عربي ({PRICES['ar']} ج)", "mk:lang:ar", BLUE), button(f"🇬🇧 إنجليزي ({PRICES['en']} ج)", "mk:lang:en", BLUE)],
            [button(f"🇪🇬🇬🇧 الاتنين ({PRICES['both']} ج)", "mk:lang:both", BLUE)], nav)
    if step == "files":
        return files_screen(data, top, nav)
    if step == "military":
        choices = [button(name, f"mk:mil:{key}", BLUE) for key, name in MILITARY.items()]
        return top + "🎖 موقفك من التجنيد؟", keyboard(choices, [button("⏭ مش محتاج أكتبه", f"mk:skip:{step}")], nav)
    if step in PARTS:
        return group_screen(step, data, top, nav)
    text, example = ASK[step]
    old = None if "." in step else data.get(step)
    shown = f"\n\nالمكتوب دلوقتي:\n<b>{escape('، '.join(old) if isinstance(old, list) else old)}</b>" if old else ""
    skip = [button("⏭ سيبه زي ما هو", f"mk:keep:{step}")] if old else []
    if step in OPTIONAL:
        skip.append(button("🗑 شيله" if old else "⏭ تخطّي", f"mk:skip:{step}"))
    return (f"{top}{text}\n\n<i>مثال:</i>\n<i>{escape(example)}</i>{shown}\n\n✍️ اكتب الإجابة في رسالة، بالعربي أو الإنجليزي زي ما تحب.",
            keyboard(skip, in_files(step, data), nav))


def in_files(step: str, data: dict) -> list:
    return [button("📎 موجودة في ملفاتي", f"mk:infile:{step}")] if step in IN_FILES and data.get("files") else []


def files_screen(data: dict, top: str, nav: list) -> View:
    sent = data.get("files") or []
    text = "📎 عندك CV قديم أو شهادات أو أي مستندات؟\n\nابعتهم هنا، صور أو ملفات. كل ما الفريق يعرف عنك أكتر، الـ CV يطلع أقوى. لو معندكش، عدّي الخطوة."
    if sent:
        text = f"📎 استلمت <b>{len(sent)}</b>:\n" + "\n".join(f"• {escape(f['name'])}" for f in sent) + "\n\nعندك حاجة تانية؟ ابعتها، أو دوس «كمّل»."
        go = [button("➡️ كمّل", "mk:next:files", GREEN)]
    else:
        go = [button("⏭ معنديش", "mk:next:files")]
    return top + text, keyboard(go, [button("🗑 امسح الملفات", "mk:nofiles:files")] if sent else [], nav)


def group_screen(step: str, data: dict, top: str, nav: list) -> View:
    entries = data.get(step) or []
    jobs = step == "jobs"
    lines = [f"{i}. <b>{escape(e['title' if jobs else 'degree'])}</b>\n{escape(e['company' if jobs else 'school'])} • "
             f"{escape(e['dates' if jobs else 'year'])}" for i, e in enumerate(entries, 1)]
    if entries:
        text = ("💼 خبراتك:" if jobs else "🎓 مؤهلاتك:") + "\n\n" + "\n\n".join(lines)
    elif jobs:
        text = "💼 اشتغلت قبل كده؟\n\nابدأ بالأقدم. والتدريب محسوب."
    else:
        text = "🎓 ضيف مؤهلك الدراسي."
    add = [button(("📝 ضيف شغل تاني" if jobs else "📝 ضيف مؤهل تاني") if entries else
                  ("📝 أيوه، أضيف شغل" if jobs else "📝 ضيف المؤهل"), f"mk:add:{step}", None if entries else BLUE)]
    remove = [button(f"🗑 شيل {i}", f"mk:del:{step}:{i - 1}") for i in range(1, len(entries) + 1)]
    go = [button("➡️ كمّل" if entries else "⏭ لسه مشتغلتش", f"mk:next:{step}", GREEN if entries else None)] if entries or jobs else []
    return top + text, keyboard(
        add if len(entries) < MOST[step] else [], go, [] if entries else in_files(step, data), *rows_of(remove, 3), nav)


def review(data: dict) -> View:
    if lacks := missing(data):
        return ("<b>📄 فاضل حاجة بسيطة</b>\n\nكمّل دول من «عدّل»:\n" + "\n".join(f"• {x}" for x in lacks),
                keyboard([button("✏️ عدّل", "mk:edit", BLUE)], [HOME]))
    return (
        "<b>📄 راجع بياناتك قبل الطلب</b>\n━━━━━━━━━━\n" + preview(data) + "\n━━━━━━━━━━",
        keyboard([button(f"🚀 نفّذ الطلب ({PRICES[data['lang']]} ج)", "mk:make", GREEN)],
                 [button("✏️ عدّل", "mk:edit"), button("🗑 امسحه", "mk:wipe")], [HOME]))


def edit_menu() -> View:
    return "<b>✏️ عايز تعدّل إيه؟</b>", keyboard(
        *rows_of([button(NAMES[s], f"mk:edit:{s}") for s in STEPS], 3), [button("🔙 رجوع للمراجعة", "mk:go"), HOME])


async def pay_screen(user_id: int, data: dict, db: Database) -> View:
    """After every question is answered: pay, or charge the wallet first."""
    balance, price = await db.balance(user_id), PRICES[data["lang"]]
    back = [button("🔙 رجوع", "mk:go"), HOME]
    if balance >= price:
        return (f"<b>💳 تأكيد الطلب</b>\n\nاللغة: {LANGS[data['lang']]}\nالسعر: {price} ج\nرصيدك: {balance} ج\nهيتبقى: {balance - price} ج",
                keyboard([button(f"✅ ادفع {price} ج وابعت الطلب", "mk:buy", GREEN)], back))
    return (f"<b>🎉 طلبك جاهز، والفريق مستني يبدأ!</b>\n\nالسعر: {price} ج\nرصيدك: {balance} ج\n\n"
            "اشحن رصيدك، وبعدها ابعت الطلب. إجاباتك محفوظة.",
            keyboard([button("⚡ اشحن رصيدك", "pay:top", GREEN)], back))


# ---- the flow ----

async def ask(user_id: int, step: str, data: dict, db: Database) -> View:
    """Move to a step, and wait for its answer when it is a typed one or a file."""
    if step == "review":
        data["done"] = True
        data.pop("draft", None)
    await db.save_cv(user_id, step, data)
    await db.wait_for(user_id, "cv" if step in ASK or step == "files" else None)
    return review(data) if step == "review" else question(step, data)


async def current(user_id: int, db: Database) -> View:
    cv = await db.cv(user_id)
    return await ask(user_id, cv["step"], cv["data"], db) if cv else await ask(user_id, "lang", {}, db)


def file_of(message: Message) -> dict | None:
    """What is needed to send the file on. The file itself stays with Telegram."""
    if message.document:
        return {"kind": "document", "id": message.document.file_id, "name": (message.document.file_name or "ملف")[:60]}
    if message.photo:
        return {"kind": "photo", "id": message.photo[-1].file_id, "name": (message.caption or "صورة")[:60]}
    return None


def build_cv_router() -> Router:
    from .orders import announce, build_orders_router  # it needs the names above

    router = Router()
    router.message.filter(F.chat.type == "private")
    router.include_router(build_orders_router())

    async def front(user_id: int, db: Database) -> View:
        return intro(await db.cv(user_id), await db.cv_orders(user_id, 3))

    @router.message(Command("cv"))
    async def start(message: Message, db: Database):
        await db.user(message.from_user.id)
        text, markup = await front(message.from_user.id, db)
        await message.answer(text, reply_markup=markup, parse_mode="HTML")

    @router.message(Waiting("cv"))
    async def answer(message: Message, db: Database):
        uid = message.from_user.id
        cv = await db.cv(uid)
        if cv is None:
            text, markup = await current(uid, db)
        else:
            step, data = cv["step"], cv["data"]
            if file := file_of(message):  # welcome at any question
                full = len(data.get("files") or []) >= MOST["files"]
                if not full:
                    data["files"] = [*(data.get("files") or []), file]
                    await db.save_cv(uid, step, data)
                text, markup = question(step, data)
                if full or step != "files":
                    text = (f"⚠️ آخرنا {MOST['files']} ملفات." if full else "📎 الملف اتضاف لطلبك.") + "\n\n" + text
            else:
                value, wrong = read(step, message.text or message.caption or "")
                if step == "files":
                    wrong = "ابعت صورة أو ملف، أو دوس الزرار 👇"
                if wrong:
                    text, markup = question(step, data)
                    text = f"⚠️ {wrong}\n\n{text}"
                else:
                    store(step, value, data)
                    text, markup = await ask(uid, after(step, data), data, db)
        await message.answer(text, reply_markup=markup, parse_mode="HTML")

    @router.callback_query(F.data == "mk:buy")
    async def buy(query: CallbackQuery, bot: Bot, db: Database, settings: Settings):
        uid = query.from_user.id
        cv = await db.cv(uid)
        order = await db.order_cv(uid, PRICES) if cv and cv["data"].get("done") and not missing(cv["data"]) else None
        await ack(query)
        if order is None:
            # Nothing to order: a double tap, or answers that changed since the button was made.
            await show(query, bot, *(await pay_screen(uid, cv["data"], db) if cv and not missing(cv["data"]) else await front(uid, db)))
            return
        await db.wait_for(uid, None)
        await show(query, bot,
                   f"<b>✅ طلبك #{order} وصل لفريق العمل</b>\n\nالفريق هيراجع بياناتك ويكتب الـ CV باحتراف، وهيوصلك هنا في البوت أول ما يخلص. "
                   "ولو احتجنا أي تفاصيل هنكلمك.\n\nتابع حالة طلبك من /cv",
                   keyboard([button("📦 طلباتي", "mk"), HOME]))
        await announce(order, bot, db, settings)

    @router.callback_query(F.data.regexp(r"^mk(:|$)"))
    async def press(query: CallbackQuery, bot: Bot, db: Database):
        uid = query.from_user.id
        await db.user(uid)
        _, action, arg, extra = [*query.data.split(":"), "", "", ""][:4]
        cv = await db.cv(uid)
        note = None
        if cv is None and action not in ("", "go", "new"):
            await ack(query)
            await show(query, bot, *await front(uid, db))
            return
        step, data = (cv["step"], cv["data"]) if cv else ("lang", {})
        # Buttons of an older question must not answer the one on the screen now.
        if action in ("skip", "keep", "back", "next", "add", "del", "infile", "nofiles") and arg != step \
                or action == "mil" and step != "military":
            action = "go"

        if action == "":
            await db.wait_for(uid, None)
            view = await front(uid, db)
        elif action == "go":
            view = await current(uid, db)
        elif action in ("new", "wipe") and cv and arg != "yes":
            view = ("<b>🗑 نمسح إجاباتك؟</b>\n\nالإجابات اللي لسه مبعتهاش هتتمسح. طلباتك القديمة مش هتتأثر.",
                    keyboard([button("🗑 أيوه، امسح", f"mk:{action}:yes", RED)], [button("🔙 لا، ارجع", "mk:go"), HOME]))
        elif action in ("new", "wipe"):
            await db.delete_cv(uid)
            await db.wait_for(uid, None)
            view = await ask(uid, "lang", {}, db) if action == "new" else await front(uid, db)
            note = "🗑 اتمسح" if action == "wipe" else None
        elif action == "lang" and arg in LANGS:
            data["lang"] = arg
            view = await ask(uid, after(step, data) if step == "lang" else step, data, db)
        elif action == "mil" and arg in MILITARY:
            store("military", arg, data)
            view = await ask(uid, after(step, data), data, db)
        elif action == "skip" and step in OPTIONAL:
            store(step, None, data)
            view = await ask(uid, after(step, data), data, db)
        elif action == "infile" and step in IN_FILES and data.get("files"):
            store(step, None, data)
            data["infile"].append(step)
            view = await ask(uid, after(step, data), data, db)
        elif action == "nofiles":
            data["files"], data["infile"] = [], []
            view = await ask(uid, step, data, db)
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
        elif action == "next" and (step in ("jobs", "files") or data.get(step)):
            view = await ask(uid, after(step, data), data, db)
        elif action == "edit" and data.get("done"):
            data.pop("draft", None)
            view = await ask(uid, arg, data, db) if arg in STEPS else edit_menu()
        elif action == "make" and data.get("done") and not missing(data):
            view = await pay_screen(uid, data, db)
        else:
            view = await current(uid, db)
        await ack(query, note)
        await show(query, bot, *view)

    return router
