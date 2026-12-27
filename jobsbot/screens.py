"""Every screen a user sees. Each function returns (HTML text, buttons).

Choosing goes sector -> domain -> specialty (-> branch). Menus hold no state:
a button carries everything it needs, so old messages keep working.
"""
from datetime import datetime, timezone
from html import escape

from aiogram.enums import ButtonStyle
from aiogram.types import InlineKeyboardButton as Button
from aiogram.types import InlineKeyboardMarkup

from .config import Settings
from .db import Database
from .places import PLACES
from .taxonomy import Node, Taxonomy, parent
from .template import day_of, parse, pay_of, short_title
from .traits import EXPERIENCE
from .traits import WORK as WORK_TYPES

View = tuple[str, InlineKeyboardMarkup]

GREEN, BLUE, RED = ButtonStyle.SUCCESS, ButtonStyle.PRIMARY, ButtonStyle.DANGER
MINE_PAGE = 8
SEARCH_TIP = "💡 أسرع طريقة: دوس «ابحث» أو اكتب شغلك في رسالة، زي «محاسب تكاليف»."
SEARCH = "🔍 ابحث عن شغلك..."

LATEST, MINE, ADD, SETTINGS = "🆕 أحدث الوظايف", "🎯 تخصصاتي", "📝 إضافة تخصص", "⚙️ الإعدادات"
TODAY, CV = "📋 ملخص اليوم", "🔥 إحنا هنقدّملك (قريبًا)"
MAKE, WALLET, MY = "📄 CV احترافي", "💎 محفظتي", "📦 طلباتي"
SAVED, APPLIED, PLACE = "⭐ المحفوظة", "📮 تقديماتي", "📍 المحافظة"
WORK, EXP = "🕒 نوع الشغل", "📈 الخبرة"

HELP = (
    "<b>❓ إزاي البوت بيشتغل</b>\n\n"
    "1️⃣ اختار تخصص أو أكتر من «إضافة تخصص»، أو اكتب شغلك في رسالة.\n"
    "2️⃣ أول ما تنزل وظيفة تناسبك هتوصلك هنا.\n"
    "3️⃣ عدّل اختياراتك في أي وقت من «تخصصاتي».\n\n"
    "<b>الأوامر</b>\n"
    "/latest أحدث الوظايف\n"
    "/today ملخص وظايف اليوم\n"
    "/mine تخصصاتي\n"
    "/topics إضافة تخصص\n"
    "/saved الوظايف المحفوظة\n"
    "/applied الوظايف اللي قدّمت عليها\n"
    "/places المحافظات\n"
    "/experience سنين الخبرة\n"
    "/work نوع الشغل\n"
    "/setup ضبط الحساب خطوة بخطوة\n"
    "/cv اطلب CV احترافي\n"
    "/orders طلباتي، واستلام الـ CV تاني\n"
    "/wallet محفظتي وشحن الرصيد\n"
    "/paysupport مشكلة في الدفع\n"
    "/terms شروط الدفع\n"
    "/settings الإعدادات\n"
    "/channel القناة\n"
    "/stop إيقاف الوظايف\n"
    "/delete_me حذف بياناتي\n\n"
    "📮 قدّمت على وظيفة؟ دوس «قدّمت» تحتها عشان تتسجل في «تقديماتي».\n"
    "🚩 إعلان مش مظبوط؟ دوس «بلّغ» تحت الوظيفة.\n"
    "⚠️ متدفعش فلوس لأي حد مقابل وظيفة أو مقابلة."
)


# ---- building blocks ----

# "›" is mirrored in Arabic text, so it points left there, the way forward.

def keyboard(*rows: list[Button]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[row for row in rows if row])


def button(text: str, data: str, style: str | None = None) -> Button:
    return Button(text=text, callback_data=data, style=style)


def rows_of(buttons: list[Button], width: int) -> list[list[Button]]:
    return [buttons[i:i + width] for i in range(0, len(buttons), width)]


def grid(buttons: list[Button], longest: int = 17) -> list[list[Button]]:
    """Two columns, or one when a label would be cut on a phone."""
    return rows_of(buttons, 1 if any(len(b.text) > longest for b in buttons) else 2)


def chosen(key: str, topics: set[str]) -> bool:
    """Chosen itself, or covered by a wider choice."""
    return any(key == t or key.startswith(t + ".") for t in topics)


def inside(key: str, topics: set[str]) -> int:
    return sum(t.startswith(key + ".") for t in topics)


def opener(name: str, data: str, whole: bool, count: int) -> Button:
    """A button that opens another list, and shows what is chosen in it."""
    if whole:
        return button(f"✅ {name}", data, GREEN)
    return button(f"{name} ({count})", data, GREEN) if count else button(name, data)


def checkbox(node: Node, topics: set[str]) -> Button:
    on = chosen(node.key, topics)
    return button(("✅ " if on else "⬜ ") + node.name, f"t:{node.key}", GREEN if on else None)


def plural(n: int, one: str, two: str, few: str, many: str) -> str:
    """Arabic counting: تخصص واحد، تخصصين، 3 تخصصات، 11 تخصص."""
    return one if n == 1 else two if n == 2 else f"{n} {few}" if 3 <= n <= 10 else f"{n} {many}"


def choices_count(n: int) -> str:
    return plural(n, "اختيار واحد", "اختيارين", "اختيارات", "اختيار")


def jobs_count(n: int) -> str:
    return plural(n, "وظيفة واحدة", "وظيفتين", "وظايف", "وظيفة")


def place_names(keys: list[str]) -> str:
    if not keys:
        return "كل المحافظات"
    return PLACES.label(keys[:4]) + (f" و{len(keys) - 4} كمان" if len(keys) > 4 else "")


def work_names(user) -> str:
    return "، ".join(WORK_TYPES[k] for k in user["work"])


def experience_name(user) -> str:
    return "، ".join(name for years, name in EXPERIENCE.items() if years in user["experience"])


def summary(topics: set[str], taxonomy: Taxonomy, limit: int = 12) -> str:
    """Choices grouped by domain, one line each."""
    lines = []
    for domain in taxonomy.domains:
        if domain.key in topics:
            lines.append(f"• <b>{escape(domain.short)}</b>: المجال كله")
            continue
        names = []
        for spec in domain.children:
            if spec.key in topics:
                names.append(spec.name)
            elif branches := [b.name for b in spec.children if b.key in topics]:
                names.append(f"{spec.name} ({'، '.join(branches)})")
        if names:
            more = f" و{len(names) - 6} كمان" if len(names) > 6 else ""
            lines.append(f"• <b>{escape(domain.short)}</b>: {escape('، '.join(names[:6]))}{more}")
    if len(lines) > limit:
        lines = lines[:limit] + [f"و{len(lines) - limit} مجالات كمان"]
    return "\n".join(lines)


def footer(topics: set[str], back: str) -> list[list[Button]]:
    """The last rows of every choosing screen: finish, then go back."""
    done = [button(f"👍 تم ({len(topics)})", "done", BLUE)] if topics else []
    return [done, [button("🔙 رجوع", back), button("🏠 الرئيسية", "home")]]


# ---- main screens ----

async def home(user_id: int, name: str, db: Database, taxonomy: Taxonomy) -> View:
    user, topics = await db.user(user_id), await db.topics(user_id)
    mine = [button(MY, "my")] if not topics and await db.cv_orders(user_id, 1) else []  # came for a CV only
    if not topics and user["setup"] is not None:
        return (
            f"<b>أهلًا {escape(name)} 👋</b>\n\n"
            "هنا بتوصلك وظايف مصر اللي تناسبك بس، أول ما تنزل، ومجانًا.\n\n"
            "<b>⚡ فعّل حسابك في 5 خطوات سريعة:</b>\n"
            "🎯 تخصصك\n📍 محافظتك\n📈 سنين خبرتك\n🕒 نوع الشغل\n🔔 الإشعارات\n\n"
            "الأولى بس هي الأساسية، والباقي تقدر تعديه. وكله بيتعدل بعدين في أي وقت.",
            keyboard([button("🚀 يلا نبدأ", "setup", GREEN)], mine, [button("❓ إزاي البوت بيشتغل", "help")]),
        )
    if not topics:
        return (
            f"<b>أهلًا {escape(name)} 👋</b>\n\n"
            "هنا بتوصلك وظايف مصر اللي في تخصصك بس، أول ما تنزل، ومجانًا.\n\n"
            "محتاج منك حاجة واحدة: تختار تخصصك.\n\n" + SEARCH_TIP,
            keyboard([button(SEARCH, "find", BLUE)], [button("🚀 اختار تخصصك", "sec", BLUE)], mine, [button("❓ إزاي البوت بيشتغل", "help")]),
        )
    active, helper = user["state"] == "active", await db.can_apply(user_id)
    received = await db.received(user_id)
    lines = [
        "<b>🏠 الرئيسية</b>", "",
        "🟢 الوظايف شغالة" if active else "⏸ الوظايف متوقفة",
        f"🎯 عندك {choices_count(len(topics))}",
        f"📍 {place_names(user['places'])}",
        *([f"📈 خبرة: {years}"] if (years := experience_name(user)) else []),
        *([f"🕒 {work}"] if (work := work_names(user)) else []),
        "📬 وصلك آخر 7 أيام: " + (jobs_count(received) if received else "لسه مفيش"),
        "", "📄 <b>CV احترافي من فريق عمل متكامل</b> بـ 99 جنيه بس",
        "📨 <b>جديد:</b> سجّل بياناتك مرة واحدة، وإحنا نقدّملك على الشركات" if helper else
        "🔥 <b>قريبًا:</b> ارفع سيرتك الذاتية مرة واحدة، وإحنا نقدّملك على الشركات",
    ]
    first = button(LATEST, "latest", BLUE) if active else button("▶️ شغّل الوظايف", "resume", GREEN)
    return "\n".join(lines), keyboard(
        [button("⚡ كمّل تفعيل حسابك", "setup", GREEN)] if user["setup"] is not None else [],
        [first],
        [button("📨 قدّملي على الشركات", "ap", GREEN) if helper else button(CV, "cv", GREEN)],
        [button(MAKE, "mk"), button(WALLET, "pay")],
        [button(TODAY, "today"), button(MY, "my")],
        [button(MINE, "mine"), button(ADD, "sec")],
        [button(SAVED, "saved"), button(APPLIED, "applied")],
        [button(PLACE, "pl"), button(EXP, "exp")],
        [button(WORK, "work"), button(SETTINGS, "set")],
        [button("❓ المساعدة", "help")],
    )


def help_screen() -> View:
    return HELP, keyboard([button("🎯 اختار تخصصك", "sec", BLUE)], [button("🏠 الرئيسية", "home")])


async def settings_screen(user_id: int, db: Database) -> View:
    user = await db.user(user_id)
    active, general, quiet = user["state"] == "active", user["include_general"], user["quiet"]
    text = (
        "<b>⚙️ الإعدادات</b>\n\n"
        f"<b>استقبال الوظايف:</b> {'🟢 شغال' if active else '⏸ متوقف'}\n\n"
        f"<b>الإعلانات العامة:</b> {'✅ شغالة' if general else '⬜ مقفولة'}\n"
        "<i>إعلانات في مجالك من غير تحديد التخصص، زي «مطلوب مهندسين». "
        "شغّلها لو عايز فرص أكتر.</i>\n\n"
        f"<b>ساعات الهدوء:</b> {'🌙 شغالة' if quiet else '⬜ مقفولة'}\n"
        "<i>من 11 بالليل لـ 8 الصبح مفيش رسايل، والوظايف بتوصلك الصبح.</i>"
    )
    return text, keyboard(
        [button("⏸ إيقاف الوظايف", "stop") if active else button("▶️ تشغيل الوظايف", "resume", GREEN)],
        [button("✅ الإعلانات العامة" if general else "⬜ الإعلانات العامة", "gen", GREEN if general else None)],
        [button("✅ ساعات الهدوء" if quiet else "⬜ ساعات الهدوء", "quiet", GREEN if quiet else None)],
        [button(PLACE, "pl"), button(EXP, "exp")],
        [button(WORK, "work"), button("🪄 ضبط خطوة بخطوة", "setup")],
        [button("🗑 حذف بياناتي", "del", RED)],
        [button("🏠 الرئيسية", "home")],
    )


def delete_screen() -> View:
    return (
        "<b>🗑 حذف بياناتك</b>\n\nهنمسح حسابك واختياراتك والوظايف المحفوظة وتقديماتك وطلبات الـ CV وملفاتها وسجل اللي وصلك. مفيش رجوع في الخطوة دي. رصيدك وسجل الدفع بيفضلوا محفوظين، وطلب الـ CV المفتوح بيفضل لحد ما يتسلم.\n\n"
        "لو عايز توقف الرسايل بس، استخدم «إيقاف الوظايف».",
        keyboard([button("🗑 أيوه، امسح كل حاجة", "delete", RED)], [button("🔙 لا، ارجع", "set")]),
    )


async def places_screen(user_id: int, db: Database) -> View:
    mine = (await db.user(user_id))["places"]
    buttons = [
        button(("✅ " if k in mine else "⬜ ") + name, f"pl:{k}", GREEN if k in mine else None)
        for k, name in PLACES.names.items()
    ]
    everywhere = button(("⬜ " if mine else "✅ ") + "كل المحافظات", "pl:all", None if mine else GREEN)
    return (
        "<b>📍 المحافظات</b>\nاختار الأماكن اللي تقدر تشتغل فيها.\n\n"
        "<i>الشغل من البيت، والإعلانات اللي مكانها مش مكتوب، بيوصلوك في كل الأحوال.</i>",
        keyboard([everywhere], *rows_of(buttons, 3), [button("🎯 تخصصاتي", "mine"), button("🏠 الرئيسية", "home")]),
    )


async def work_screen(user_id: int, db: Database) -> View:
    user = await db.user(user_id)

    def check(on: bool, name: str, key: str) -> Button:
        return button(("✅ " if on else "⬜ ") + name, f"work:{key}", GREEN if on else None)

    text = (
        "<b>🕒 نوع الشغل</b>\nاختار اللي يناسبك، أو سيبهم فاضيين لو أي نوع ينفعك.\n\n"
        "<i>إعلانات كتير مش بتكتب النوع، فهتوصلك برضه عشان متفوتكش فرصة، "
        "وبنخبي اللي مكتوب فيها فول تايم.</i>"
    )
    rows = grid([check(k in user["work"], name, k) for k, name in WORK_TYPES.items()])
    if user["work"]:
        text += "\n\n<b>المكتوب صراحة بس:</b> <i>هيوصلك اللي كاتب النوع اللي اخترته بس، والعدد هيقل كتير.</i>"
        rows.append([check(user["work_strict"], "المكتوب صراحة بس", "strict")])
    return text + await filter_effect(user, db), keyboard(*rows, [button("🏠 الرئيسية", "home")])


async def filter_effect(user, db: Database) -> str:
    """What the experience and work choices leave, so nobody hides everything without knowing."""
    if not user["experience"] and not user["work"]:
        return ""
    passing, total = await db.work_effect(user["id"])
    if not total:
        return ""
    return f"\n\n📊 باختياراتك، كان هيناسبك <b>{passing}</b> من {total} في تخصصاتك آخر 7 أيام."


async def experience_screen(user_id: int, db: Database) -> View:
    user = await db.user(user_id)

    def option(value: int | None, name: str) -> Button:
        on = not user["experience"] if value is None else value in user["experience"]
        return button(("✅ " if on else "⬜ ") + name, f"exp:{'any' if value is None else value}", GREEN if on else None)

    return (
        "<b>📈 سنين الخبرة</b>\nاختار كل اللي يناسبك، ينفع أكتر من واحد.\n\n"
        "<i>هتوصلك الوظايف اللي طالبة السنين اللي اخترتها بس. لو ينفعك شغل من غير خبرة، علّم على «معنديش خبرة» كمان. "
        "والإعلان اللي مش كاتب عدد السنين بيوصلك عادي.</i>"
        + await filter_effect(user, db),
        keyboard(*grid([option(v, n) for v, n in EXPERIENCE.items()]), [option(None, "كل الخبرات")],
                 [button("🏠 الرئيسية", "home")]),
    )


async def alerts_screen(user_id: int, db: Database) -> View:
    """The two switches of the settings screen, for the guided setup."""
    user = await db.user(user_id)
    general, quiet = user["include_general"], user["quiet"]
    return (
        "<b>🔔 الإشعارات</b>\n\n"
        "<b>ساعات الهدوء:</b> <i>من 11 بالليل لـ 8 الصبح مفيش رسايل، والوظايف بتوصلك الصبح.</i>\n\n"
        "<b>الإعلانات العامة:</b> <i>إعلانات في مجالك من غير تحديد التخصص، زي «مطلوب مهندسين». "
        "شغّلها لو عايز فرص أكتر.</i>",
        keyboard(
            [button(("✅" if quiet else "⬜") + " ساعات الهدوء", "quiet", GREEN if quiet else None)],
            [button(("✅" if general else "⬜") + " الإعلانات العامة", "gen", GREEN if general else None)],
        ),
    )


def job_list(title: str, empty: str, jobs: list, page: int, action: str) -> View:
    """Pages of (job id, label); each opens its job."""
    home_row = [button("🏠 الرئيسية", "home")]
    if not jobs:
        return f"{title}\n\n{empty}", keyboard(home_row)
    pages = (len(jobs) + MINE_PAGE - 1) // MINE_PAGE
    page = min(max(page, 0), pages - 1)
    rows = [[button(label[:62], f"job:open:{i}")] for i, label in jobs[page * MINE_PAGE:(page + 1) * MINE_PAGE]]
    nav = [button("السابق", f"{action}:{page - 1}")] if page else []
    nav += [button("التالي", f"{action}:{page + 1}")] if page < pages - 1 else []
    return f"{title}\nعندك {jobs_count(len(jobs))}. دوس على أي واحدة تفتحها.", keyboard(*rows, nav, home_row)


async def saved_screen(user_id: int, page: int, db: Database) -> View:
    jobs = [(j["id"], f"💼 {short_title(j["body"])}") for j in await db.saved(user_id)]
    return job_list(
        "<b>⭐ الوظايف المحفوظة</b>",
        "لسه محفظتش حاجة. دوس «احفظها» تحت أي وظيفة عشان ترجعلها بعدين.", jobs, page, "saved",
    )


async def applied_screen(user_id: int, page: int, db: Database) -> View:
    jobs = [(j["id"], f"{j['day']} • {short_title(j["body"])}") for j in await db.applied(user_id)]
    text, markup = job_list(
        "<b>📮 تقديماتي</b>",
        "لسه مسجلتش أي تقديم. بعد ما تقدم على وظيفة، دوس «قدّمت» تحتها وهتلاقيها هنا بتاريخها.", jobs, page, "applied",
    )
    return text, keyboard(*markup.inline_keyboard[:-1], [button(CV, "cv", GREEN)], markup.inline_keyboard[-1])


TODAY_PAGE = 10


async def today_screen(user_id: int, arg: str, db: Database, taxonomy: Taxonomy) -> View:
    """Today's jobs of one of the user's domains, in one message. arg: "", or "domain:page"."""
    title = f"<b>📋 ملخص اليوم</b>\n🗓 {day_of(datetime.now(timezone.utc))}"
    home_row = [button("🏠 الرئيسية", "home")]
    domains = {t.split(".")[0] for t in await db.topics(user_id)}
    mine = [key for key in taxonomy.by_key if key in domains]
    if not mine:
        return f"{title}\n\nاختار تخصصك الأول، وبعدها هتلاقي هنا وظايف اليوم فيه.", keyboard(
            [button("🚀 اختار تخصصك", "sec", BLUE)], home_row)
    domain, _, page = arg.partition(":")
    if domain not in mine:
        if len(mine) > 1:
            counts = await db.today_counts(user_id)
            mine.sort(key=lambda d: -counts.get(d, 0))
            return f"{title}\n\nعايز ملخص أنهي مهنة؟", keyboard(
                *grid([button(f"{taxonomy.by_key[d].short} ({counts.get(d, 0)})", f"today:{d}:0",
                              BLUE if counts.get(d) else None) for d in mine]), home_row)
        domain = mine[0]
    jobs = await db.today_jobs(user_id, domain)
    name = escape(taxonomy.by_key[domain].short)
    other = [button("🔙 مهنة تانية", "today")] if len(mine) > 1 else []
    if not jobs:
        return (
            f"{title}\n\n<b>{name}</b>: لسه مفيش وظايف النهارده تناسب اختياراتك. أول ما تنزل هتوصلك 🔔",
            keyboard([button(LATEST, "latest", BLUE)], [*other, *home_row]),
        )
    pages = -(-len(jobs) // TODAY_PAGE)
    page = min(int(page) if page.isdecimal() else 0, pages - 1)
    start = page * TODAY_PAGE
    lines, numbers = [], []
    for i, job in enumerate(jobs[start:start + TODAY_PAGE], start + 1):
        ad = parse(job["body"])
        facts = " • ".join(f"{icon} {escape(fact[:60])}" for icon, fact in (("📍", ad.place), ("💰", pay_of(ad))) if fact)
        lines.append(f"<b>{i}.</b> {escape(short_title(job['body'])[:90])}" + (f"\n{facts}" if facts else ""))
        numbers.append(button(str(i), f"day:{job['id']}"))
    nav = [button("السابق", f"today:{domain}:{page - 1}")] if page else []
    nav += [button("التالي", f"today:{domain}:{page + 1}")] if page < pages - 1 else []
    head = f"{title}\n💼 <b>{name}</b>: {jobs_count(len(jobs))}" + (f" (صفحة {page + 1} من {pages})" if pages > 1 else "")
    return f"{head}\n\n" + "\n\n".join(lines) + "\n\n👇 دوس على رقم الوظيفة تفتح تفاصيلها ورابط التقديم، أو «ابعتلي الكل».", keyboard(
        [button(f"📬 ابعتلي الكل ({len(jobs)})", f"dayall:{domain}", GREEN)] if len(jobs) > 1 else [],
        *rows_of(numbers, 5), nav, [*other, *home_row])


# ---- choosing ----

async def sectors_screen(user_id: int, db: Database, taxonomy: Taxonomy) -> View:
    topics = await db.topics(user_id)
    buttons = [
        opener(s.name, f"d:{s.only.key}" if s.only else f"s:{s.key}", bool(s.only and s.only.key in topics),
               sum(t.split(".")[0] in {d.key for d in s.domains} for t in topics))
        for s in taxonomy.sectors.values()
    ]
    return (
        "<b>🎯 اختيار التخصص</b>\nدوس على مجالك، وتقدر تختار أكتر من واحد.\n\n" + SEARCH_TIP,
        keyboard([button(SEARCH, "find", BLUE)], *rows_of(buttons, 3), *([[button(f"👍 تم ({len(topics)})", "done", BLUE)]] if topics else []),
                 [button("🏠 الرئيسية", "home")]),
    )


async def sector_screen(user_id: int, key: str, db: Database, taxonomy: Taxonomy) -> View:
    topics, sector = await db.topics(user_id), taxonomy.sectors[key]
    buttons = [opener(d.short, f"d:{d.key}", d.key in topics, inside(d.key, topics)) for d in sector.domains]
    return (
        f"<b>{escape(sector.name)}</b>\nاختار الأقرب لشغلك:",
        keyboard(*grid(buttons), *footer(topics, "sec")),
    )


async def node_screen(user_id: int, key: str, db: Database, taxonomy: Taxonomy) -> View:
    """A domain with its specialties, or a specialty with its branches."""
    topics, node, up = await db.topics(user_id), taxonomy.by_key[key], parent(key)
    sector = taxonomy.sector(key)
    whole = chosen(key, topics)
    path = ([] if sector.only else [sector.name]) + ([taxonomy.by_key[up].short] if up else [])
    where = escape(" › ".join(path)) + "\n" if path else ""
    count = inside(key, topics)
    if whole:
        status = "✅ مختار الكل. دوس على أي واحد لو عايز تستبعده."
    elif count:
        status = f"✅ مختار {choices_count(count)}. الاختيار بيتحفظ لوحده."
    else:
        status = "دوس على اللي يناسبك، وتقدر تختار أكتر من واحد."
    title = "اختار الفرع" if up else "اختار التخصص"
    buttons = [
        opener(c.name + " ›", f"d:{c.key}", chosen(c.key, topics), inside(c.key, topics))
        if c.children else checkbox(c, topics)
        for c in node.children
    ]
    everything = f"كل {'فروع' if up else 'تخصصات'} {node.short}"
    return (
        f"{where}<b>{escape(node.name)}</b>\n{title}\n\n{status}",
        keyboard(
            [button(("✅ " if whole else "⬜ ") + everything, f"w:{key}", GREEN if whole else None)],
            *grid(buttons),
            *footer(topics, f"d:{up}" if up else "sec" if sector.only else f"s:{sector.key}"),
        ),
    )


async def search_screen(user_id: int, text: str, db: Database, taxonomy: Taxonomy) -> View:
    found = taxonomy.search(text[:100])
    after = [[button("🔍 بحث تاني", "find", BLUE)], [button("📂 كل المجالات", "sec")], [button("🏠 الرئيسية", "home")]]
    if not found:
        return (
            f"🔍 ملقتش تخصص باسم «{escape(text[:40])}».\n\n"
            "جرّب كلمة أبسط، زي «محاسب» أو «فني تكييف»، أو اختار من المجالات.",
            keyboard(*after),
        )
    topics = await db.topics(user_id)
    rows = []
    for key in found:
        on = chosen(key, topics)
        opens = not parent(key) or taxonomy.by_key[key].children
        mark = "✅ " if on else "📂 " if opens else "⬜ "
        rows.append([button(mark + taxonomy.label(key), f"{'d' if opens else 't'}:{key}", GREEN if on else None)])
    return f"🔍 نتايج «{escape(text[:40])}»\nاختار اللي يناسبك:", keyboard(*rows, *after)


def live_results(text: str, topics: set[str], taxonomy: Taxonomy) -> list[tuple[str, str, str, str]]:
    """(id, title, line under it, message it sends) for the list shown while the user is still typing."""
    if not text.strip():
        keys = [d.key for s in taxonomy.sectors.values() for d in s.domains][:30]
    else:
        keys = taxonomy.search(text[:100], 20)
    if not keys:
        return [("none", "🔍 مفيش نتيجة بالاسم ده", "جرّب كلمة أبسط، زي «محاسب» أو «فني تكييف»", text[:100])]
    results = []
    for key in keys:
        path = taxonomy.path(key)
        where, _, name = path.rpartition(" › ")
        mark = "✅ " if chosen(key, topics) else ""
        results.append((key, mark + name, where or "افتح المجال واختار التخصص", path))
    return results


async def done_screen(
    user_id: int, db: Database, settings: Settings, taxonomy: Taxonomy, title: str = "✅ اختياراتك اتحفظت"
) -> View:
    topics = await db.topics(user_id)
    user = await db.user(user_id)
    active = user["state"] == "active"
    waiting = await db.count_latest(user_id, settings.job_ttl_days)
    if not active:
        tail, first = "⏸ الوظايف متوقفة عندك دلوقتي.", button("▶️ شغّل الوظايف", "resume", GREEN)
    elif waiting:
        tail = f"🆕 فيه {jobs_count(waiting)} مناسبة ليك نزلت قريب."
        first = button("📬 ابعتلي الأحدث", "latest", BLUE)
    else:
        tail, first = "أول ما تنزل وظيفة مناسبة هتوصلك هنا. 🔔", None
    return (
        f"<b>{title}</b>\n\n{summary(topics, taxonomy)}\n📍 {place_names(user['places'])}\n\n{tail}",
        keyboard([first] if first else [], [button("📍 حدد محافظتك", "pl")] if not user["places"] else [],
                 [button(ADD, "sec"), button(MINE, "mine")], [button("🏠 الرئيسية", "home")]),
    )


async def mine_screen(user_id: int, page: int, db: Database, taxonomy: Taxonomy) -> View:
    topics = await db.topics(user_id)
    if not topics:
        return (
            "<b>🎯 تخصصاتي</b>\n\nلسه مختارتش أي تخصص.\n\n" + SEARCH_TIP,
            keyboard([button(SEARCH, "find", BLUE)], [button("🚀 اختار تخصصك", "sec", BLUE)], [button("🏠 الرئيسية", "home")]),
        )
    order = {key: i for i, key in enumerate(taxonomy.by_key)}
    keys = sorted(topics, key=lambda k: order.get(k, len(order)))
    pages = (len(keys) + MINE_PAGE - 1) // MINE_PAGE
    page = min(max(page, 0), pages - 1)
    rows = []
    for key in keys[page * MINE_PAGE:(page + 1) * MINE_PAGE]:
        whole = "" if parent(key) else " (المجال كله)"
        rows.append([button(f"❌ {taxonomy.label(key)}{whole}", f"x:{key}:{page}")])
    nav = [button("السابق", f"mine:{page - 1}")] if page else []
    nav += [button("التالي", f"mine:{page + 1}")] if page < pages - 1 else []
    return (
        f"<b>🎯 تخصصاتي</b>\nعندك {choices_count(len(keys))}. دوس على أي واحد لحذفه.\n\n{summary(topics, taxonomy)}",
        keyboard(*rows, nav, [button(ADD, "sec", BLUE), button("🧹 مسح الكل", "clear", RED)],
                 [button("🏠 الرئيسية", "home")]),
    )


def clear_screen(count: int) -> View:
    return (
        f"<b>🧹 مسح الكل</b>\n\nهنمسح {choices_count(count)}، ومش هتوصلك وظايف لحد ما تختار من جديد. متأكد؟",
        keyboard([button("🧹 أيوه، امسح", "cleared", RED)], [button("🔙 لا، ارجع", "mine")]),
    )
