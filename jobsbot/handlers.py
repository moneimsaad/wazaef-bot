import logging
from html import escape

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import BaseFilter, Command, CommandObject, CommandStart
from aiogram.types import CallbackQuery, InlineKeyboardButton as Button, InlineKeyboardMarkup, Message

from .config import Settings
from .db import Database
from .ingest import Post, ingest
from .render import REASONS, job_message
from .taxonomy import Node, Taxonomy, parent

log = logging.getLogger(__name__)

PAGE = 16
HELP = (
    "<b>مساعدة</b>\n"
    "البوت بيبعتلك وظايف مصر الجديدة على حسب مجالك وتخصصك.\n\n"
    "/start - تشغيل البوت والقائمة\n"
    "/topics - اختيار المجالات والتخصصات\n"
    "/settings - اختياراتك\n"
    "/latest - أحدث الوظايف المناسبة ليك\n"
    "/channel - القناة\n"
    "/stop - توقف الرسايل، وترجع بـ /start\n"
    "/delete_me - حذف بياناتك\n\n"
    "مش لاقي مجالك؟ اكتبه في رسالة، مثال: فني تكييف، محاسب تكاليف.\n\n"
    "⚠️ متدفعش فلوس لأي حد مقابل وظيفة أو مقابلة."
)


class IsAdmin(BaseFilter):
    async def __call__(self, event: Message | CallbackQuery, settings: Settings) -> bool:
        return event.from_user is not None and event.from_user.id in settings.admin_ids


def keyboard(*rows: list[Button]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=list(rows))


def button(text: str, data: str) -> Button:
    return Button(text=text, callback_data=data)


def grid(buttons: list[Button], width: int = 2) -> list[list[Button]]:
    return [buttons[i:i + width] for i in range(0, len(buttons), width)]


async def show(query: CallbackQuery, bot: Bot, text: str, markup: InlineKeyboardMarkup | None = None) -> None:
    """Edit the menu in place, or send a new one when the old message is out of reach."""
    if isinstance(query.message, Message):
        try:
            await query.message.edit_text(text, reply_markup=markup, parse_mode="HTML")
            return
        except TelegramBadRequest as e:
            if "not modified" in str(e):
                return
    await bot.send_message(query.from_user.id, text, reply_markup=markup, parse_mode="HTML")


async def home(user_id: int, db: Database, taxonomy: Taxonomy):
    user, topics = await db.user(user_id), await db.topics(user_id)
    names = [taxonomy.label(t) for t in sorted(topics) if t in taxonomy.by_key]
    active = user["state"] == "active"
    lines = ["<b>وظائف مصر</b>", "وظايف جديدة على مدار الساعة.", ""]
    lines.append("الحالة: ✅ شغال" if active else "الحالة: ⏸ متوقف")
    if names:
        lines.append(f"اختياراتك ({len(names)}):\n" + escape("\n".join("• " + n for n in names[:20])))
        if len(names) > 20:
            lines.append(f"و{len(names) - 20} كمان")
    else:
        lines.append("مفيش اختيارات لسه. اختار مجالك وتخصصك، وهيوصلك اللي يناسبك على طول.")
    general = "✅" if user["include_general"] else "⬜️"
    return "\n".join(lines), keyboard(
        [button("🎯 اختيار المجال والتخصص", "p:0")],
        [button("🆕 أحدث الوظايف", "latest")],
        [button(f"{general} وظايف مجالي اللي تخصصها مش محدد", "general")],
        [button("⏸ إيقاف", "stop") if active else button("▶️ تشغيل", "resume")],
    )


def mark(node: Node, topics: set[str]) -> str:
    """✅ chosen, itself or through its parent; ☑️ something inside it is chosen."""
    if any(node.key == t or node.key.startswith(t + ".") for t in topics):
        return "✅ "
    return "☑️ " if any(t.startswith(node.key + ".") for t in topics) else ""


async def domains_menu(user_id: int, page: int, db: Database, taxonomy: Taxonomy):
    topics = await db.topics(user_id)
    pages = (len(taxonomy.domains) + PAGE - 1) // PAGE
    page = min(max(page, 0), pages - 1)
    shown = taxonomy.domains[page * PAGE:(page + 1) * PAGE]
    nav = [button("السابق", f"p:{page - 1}")] if page else []
    nav += [button("التالي", f"p:{page + 1}")] if page < pages - 1 else []
    return (
        f"كل المجالات - {page + 1} من {pages}\nاختار مجالك، أو اكتب شغلك في رسالة وأنا أدورلك عليه.",
        keyboard(*grid([button(mark(d, topics) + d.short, f"d:{d.key}") for d in shown]), nav,
                 [button("🏠 القائمة", "home")]),
    )


async def node_menu(user_id: int, key: str, db: Database, taxonomy: Taxonomy):
    """A domain with its specialties, or a specialty with its branches."""
    topics, node = await db.topics(user_id), taxonomy.by_key[key]
    up = parent(key)
    whole = "التخصص كله" if up else "المجال كله"
    # An item with branches opens; any other is chosen on the spot.
    buttons = [
        button(mark(c, topics) + c.name + (" ◂" if c.children else ""), f"{'d' if c.children else 't'}:{c.key}")
        for c in node.children
    ]
    page = next(i for i, d in enumerate(taxonomy.domains) if d.key == key.split(".")[0]) // PAGE
    return f"<b>{escape(taxonomy.label(key))}</b>\nاضغط على الاختيار لإضافته أو إلغائه:", keyboard(
        [button(("✅ " if mark(node, topics) == "✅ " else "") + whole, f"w:{key}")],
        *grid(buttons),
        [button("⬅️ رجوع", f"d:{up}" if up else f"p:{page}"), button("🏠 القائمة", "home")],
    )


async def latest_text(user_id: int, db: Database, settings: Settings) -> str:
    if (await db.user(user_id))["state"] != "active":
        return "البوت متوقف عندك. ابعت /start عشان تشغله."
    if not await db.topics(user_id):
        return "اختار مجالك وتخصصك الأول من /topics"
    count = await db.queue_latest(user_id, settings.job_ttl_days)
    return f"هبعتلك {count} وظايف دلوقتي 👇" if count else "مفيش وظايف جديدة في تخصصاتك دلوقتي. أول ما تنزل هتوصلك."


async def review_card(job, db: Database, taxonomy: Taxonomy):
    topics = await db.job_topics(job["id"])
    text = f"🔎 <b>مراجعة #{job['id']}</b> - {REASONS[job['review_reason']]}\n\n" + job_message(
        job, sorted(topics), taxonomy
    )
    text += "\n\nالتصنيف: " + (escape("، ".join(taxonomy.label(t) for t in sorted(topics)[:8])) or "غير مصنف")
    rows = [[button("✅ نشر", f"r:ok:{job['id']}")]] if topics else []
    rows.append([button("🎯 تحديد التخصص", f"r:cat:{job['id']}"), button("❌ رفض", f"r:no:{job['id']}")])
    return text, keyboard(*rows)


def build_router() -> Router:
    router = Router()
    router.message.filter(F.chat.type == "private")

    # ---- admin ----
    admin = Router()
    admin.message.filter(IsAdmin())
    admin.callback_query.filter(IsAdmin())

    @admin.message(Command("stats"))
    async def stats(message: Message, db: Database):
        s = await db.stats()
        await message.answer(
            f"👥 نشط {s['active']} | متوقف {s['stopped']} | حظر البوت {s['blocked']}\n"
            f"نشط من غير تخصصات: {s['no_topics']}\n\n"
            f"آخر 24 ساعة: {s['published']} وظيفة اتنشرت، {s['duplicates']} مكررة، {s['sent']} رسالة اتبعتت\n"
            f"في الطابور: {s['queued']} | رسايل فشلت: {s['failed']}\n"
            f"محتاج مراجعة: {s['review']} (/review)\n"
            + ("آخر قراءة لصفحة القناة: لسه" if s["web_minutes"] is None
               else f"آخر قراءة لصفحة القناة: من {s['web_minutes']} دقيقة")
        )

    @admin.message(Command("post"))
    async def post(message: Message, command: CommandObject, db: Database, settings: Settings, taxonomy: Taxonomy):
        source, text = message, command.args
        if not text and message.reply_to_message:
            source = message.reply_to_message
            text = source.text or source.caption
        if not text:
            await message.answer("اكتب الإعلان بعد /post أو رد بـ /post على رسالة فيها الإعلان.")
            return
        status = await ingest(Post.from_message(source, text), db, settings, taxonomy, manual=True)
        await message.answer({
            "published": "✅ اتنشر واتضاف لطابور الإرسال.",
            "review": "🔎 محتاج مراجعة: /review",
            "duplicate": "♻️ الإعلان ده متسجل قبل كده.",
            "archived": "الإعلان ده أقدم من المدة المسموحة.",
            "ignored": "مفيش نص إعلان في الرسالة دي.",
            "seen": "♻️ الرسالة دي متسجلة قبل كده.",
        }[status])

    @admin.message(Command("review"))
    async def review(message: Message, db: Database, taxonomy: Taxonomy):
        job = await db.next_review()
        if job is None:
            await message.answer("مفيش إعلانات محتاجة مراجعة 👌")
            return
        text, markup = await review_card(job, db, taxonomy)
        await message.answer(text, reply_markup=markup, parse_mode="HTML")

    @admin.callback_query(F.data.startswith("r:"))
    async def review_action(query: CallbackQuery, bot: Bot, db: Database, taxonomy: Taxonomy):
        _, action, raw_id, *rest = query.data.split(":")
        job_id = int(raw_id)
        job = await db.review_job(job_id)
        if job is None:
            await query.answer("الإعلان ده اتراجع خلاص.", show_alert=True)
            return
        if action in ("cat", "dom"):
            if action == "cat":
                buttons = [button(d.short, f"r:dom:{job_id}:{d.key}") for d in taxonomy.domains]
                width, extra = 3, []
            else:
                d = taxonomy.by_key[rest[0]]
                buttons = [button(s.name, f"r:set:{job_id}:{s.key}") for s in d.children]
                width, extra = 2, [[button("المجال كله", f"r:set:{job_id}:{d.key}")]]
            text, _ = await review_card(job, db, taxonomy)
            await show(query, bot, text, keyboard(*grid(buttons, width), *extra, [button("❌ رفض", f"r:no:{job_id}")]))
            await query.answer()
            return
        if action == "no":
            await db.reject(job_id)
            result = "❌ اترفض."
        else:
            topics = {rest[0]} if action == "set" and rest[0] in taxonomy.by_key else None
            count = await db.approve(job_id, topics)
            result = "اتراجع خلاص." if count is None else f"✅ اتنشر لـ {count} مستخدم."
        await query.answer(result)
        following = await db.next_review()
        if following is None:
            await show(query, bot, result + "\nخلصت المراجعة 👌")
        else:
            await show(query, bot, *await review_card(following, db, taxonomy))

    router.include_router(admin)

    # ---- everyone ----
    user = Router()

    @user.message(CommandStart())
    async def start(message: Message, db: Database, taxonomy: Taxonomy):
        await db.activate(message.from_user.id)
        text, markup = await home(message.from_user.id, db, taxonomy)
        await message.answer(text, reply_markup=markup, parse_mode="HTML")

    @user.message(Command("settings"))
    async def my_settings(message: Message, db: Database, taxonomy: Taxonomy):
        text, markup = await home(message.from_user.id, db, taxonomy)
        await message.answer(text, reply_markup=markup, parse_mode="HTML")

    @user.message(Command("channel"))
    async def channel(message: Message, settings: Settings):
        links = "\n".join(f"https://t.me/{c}" for c in settings.web_channels)
        await message.answer(f"القناة فيها كل الوظايف اللي بتنزل، أول بأول 👇\n{links}" if links else HELP, parse_mode="HTML")

    @user.message(Command("stop"))
    async def stop(message: Message, db: Database):
        await db.user(message.from_user.id)
        await db.deactivate(message.from_user.id)
        await message.answer("⏸ وقفنا الوظايف، واختياراتك محفوظة. ابعت /start لما تحب ترجع.")

    @user.message(Command("topics"))
    async def topics(message: Message, db: Database, taxonomy: Taxonomy):
        await db.user(message.from_user.id)
        text, markup = await domains_menu(message.from_user.id, 0, db, taxonomy)
        await message.answer(text, reply_markup=markup)

    @user.message(Command("latest"))
    async def latest(message: Message, db: Database, settings: Settings):
        await message.answer(await latest_text(message.from_user.id, db, settings))

    @user.message(Command("id"))
    async def show_id(message: Message):
        await message.answer(f"<code>{message.from_user.id}</code>", parse_mode="HTML")

    @user.message(Command("delete_me"))
    async def delete_me(message: Message):
        await message.answer(
            "هنمسح حسابك واختياراتك وسجل الوظايف اللي وصلتك. متأكد؟",
            reply_markup=keyboard([button("🗑 امسح", "delete"), button("رجوع", "home")]),
        )

    @user.message(F.text, ~F.text.startswith("/"))
    async def find(message: Message, db: Database, taxonomy: Taxonomy):
        found = taxonomy.search(message.text[:100])
        if not found:
            await message.answer(
                "ملقتش مجال بالاسم ده. اكتبه بكلمة أوضح، مثال: محاسب تكاليف، فني تكييف. أو اختار من اللستة.",
                reply_markup=keyboard([button("🎯 كل المجالات", "p:0")]),
            )
            return
        topics = await db.topics(message.from_user.id)
        buttons = [
            [button(mark(taxonomy.by_key[k], topics) + taxonomy.label(k), f"{'t' if parent(k) else 'd'}:{k}")]
            for k in found
        ]
        await message.answer("اختار اللي يناسبك:", reply_markup=keyboard(*buttons, [button("🎯 كل المجالات", "p:0")]))

    @user.message()
    async def anything_else(message: Message):
        await message.answer(HELP, parse_mode="HTML")

    @user.callback_query(F.data == "delete")
    async def delete(query: CallbackQuery, bot: Bot, db: Database):
        await db.delete_user(query.from_user.id)
        await show(query, bot, "🗑 بياناتك اتمسحت. ابعت /start لو حبيت ترجع.")
        await query.answer()

    @user.callback_query()
    async def menu(query: CallbackQuery, bot: Bot, db: Database, settings: Settings, taxonomy: Taxonomy):
        uid = query.from_user.id
        action, _, key = (query.data or "").partition(":")
        await db.user(uid)
        note = None
        if action == "latest":
            await query.answer(await latest_text(uid, db, settings), show_alert=True)
            return
        if action == "p":
            view = await domains_menu(uid, int(key) if key.isdecimal() else 0, db, taxonomy)
        elif action in ("d", "t", "w") and key in taxonomy.by_key and (action != "t" or parent(key)):
            if action != "d":
                await db.change_topics(uid, lambda old: taxonomy.toggle(old, key))
            view = await node_menu(uid, parent(key) if action == "t" else key, db, taxonomy)
        else:
            if action == "general":
                await db.toggle_general(uid)
                note = "زي إعلان «مطلوب مهندسين» من غير تحديد التخصص"
            elif action == "stop":
                await db.deactivate(uid)
            elif action == "resume":
                await db.activate(uid)
            view = await home(uid, db, taxonomy)
        await show(query, bot, *view)
        await query.answer(note)

    router.include_router(user)
    return router
