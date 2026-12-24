"""Commands and review screens for admins."""
from html import escape

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import BaseFilter, Command, CommandObject
from aiogram.types import BotCommand, CallbackQuery, InlineKeyboardMarkup, Message

from .check import report, run_checks
from .config import Settings
from .db import Database
from .ingest import Post, ingest
from .render import REPORT_REASONS, job_message
from .screens import BLUE, GREEN, RED, button, grid, rows_of, keyboard
from .taxonomy import Taxonomy
from .telegram import ack, show

REASONS = {"no_topic": "التخصص مش واضح", "no_contact": "مفيش وسيلة تواصل", "rules": "ممكن يكون مخالف لقواعد النشر",
           "reports": "المشتركين بلّغوا عنه"}
ADMIN_COMMANDS = [
    BotCommand(command="stats", description="أدمن: الأرقام"),
    BotCommand(command="review", description="أدمن: مراجعة الإعلانات"),
    BotCommand(command="post", description="أدمن: نشر إعلان"),
    BotCommand(command="broadcast", description="أدمن: رسالة لكل المشتركين"),
    BotCommand(command="check", description="أدمن: فحص التشغيل"),
]


class IsAdmin(BaseFilter):
    async def __call__(self, event: Message | CallbackQuery, settings: Settings) -> bool:
        return event.from_user is not None and event.from_user.id in settings.admin_ids


async def stats_card(db: Database):
    s = await db.stats()
    page = "لسه" if s["web_minutes"] is None else f"من {s['web_minutes']} دقيقة"
    text = (
        "<b>📊 أرقام البوت</b>\n\n"
        "<b>المشتركين</b>\n"
        f"نشط: {s['active']} (منهم {s['no_topics']} من غير تخصص)\n"
        f"جداد آخر 24 ساعة: {s['joined']}\n"
        f"لسه مكملوش التفعيل: {s['unfinished']}\n"
        f"متوقف: {s['stopped']}\n"
        f"حظر البوت: {s['blocked']}\n\n"
        "<b>آخر 24 ساعة</b>\n"
        f"وظايف اتنشرت: {s['published']}\n"
        f"إعلانات مكررة: {s['duplicates']}\n"
        f"رسايل اتبعتت: {s['sent']}\n"
        f"ضغطوا «قدّمت»: {s['applied']}\n"
        f"بلاغات: {s['reports']}\n\n"
        "<b>دلوقتي</b>\n"
        f"في الطابور: {s['queued']}\n"
        f"رسايل فشلت: {s['failed']}\n"
        f"محتاج مراجعة: {s['review']}\n"
        f"آخر قراءة لصفحة القناة: {page}"
    )
    review = [button(f"🔎 مراجعة ({s['review']})", "a:review", BLUE)] if s["review"] else []
    return text, keyboard(review, [button("📈 الطلب والمصادر", "a:growth"), button("🔄 تحديث", "a:stats")])


async def growth_card(db: Database, taxonomy: Taxonomy):
    demand = [
        f"• {taxonomy.by_key[r['domain']].name}: {r['users']} مشترك، {r['jobs']} وظيفة"
        for r in await db.demand() if r["domain"] in taxonomy.by_key
    ]
    names = {None: "دخلوا مباشرة", "share": "مشاركة وظيفة من مشترك"}
    sources = [f"• {escape(names.get(r['source'], r['source']))}: {r['users']}" for r in await db.sources()]
    text = (
        "<b>📈 الطلب والمصادر</b>\n\n"
        "<b>أكتر المجالات طلبًا</b> (والوظايف آخر 7 أيام)\n" + ("\n".join(demand) or "لسه مفيش") +
        "\n\n<b>المشتركين الجداد جم منين</b> (آخر 30 يوم)\n" + ("\n".join(sources) or "لسه مفيش") +
        "\n\n<i>عشان تقيس إعلان، حط اسمه بالإنجليزي في آخر لينك البوت، زي ‎?start=facebook</i>"
    )
    return text, keyboard([button("🔙 الأرقام", "a:stats")])


async def broadcast_card(broadcast_id: int, db: Database):
    b = await db.broadcast(broadcast_id)
    if b is None:
        return "الرسالة دي مش موجودة.", keyboard([button("📊 الأرقام", "a:stats")])
    title = f"<b>📣 رسالة جماعية #{b['id']}</b>\n\n"
    progress = f"وصلت لـ {b['sent']} من {b['total']}، وفشلت مع {b['failed']}."
    if b["status"] == "draft":
        return (
            f"{title}الرسالة اللي فوق هتتبعت لـ <b>{b['audience']}</b> مشترك نشط. متأكد؟",
            keyboard([button("✅ ابعت للكل", f"b:go:{b['id']}", GREEN), button("❌ إلغاء", f"b:stop:{b['id']}", RED)]),
        )
    if b["status"] == "sending":
        return (
            f"{title}⏳ بتتبعت.\n{progress}\n\n<i>اللي مشغل ساعات الهدوء هتوصله الصبح.</i>",
            keyboard([button("🔄 تحديث", f"b:card:{b['id']}"), button("⛔ وقف الإرسال", f"b:stop:{b['id']}", RED)]),
        )
    return title + ("⛔ اتوقفت.\n" if b["status"] == "stopped" else "✅ خلصت.\n") + progress, None


async def review_card(job, db: Database, taxonomy: Taxonomy):
    topics = await db.job_topics(job["id"])
    text = f"🔎 <b>مراجعة #{job['id']}</b> - {REASONS[job['review_reason']]}\n\n" + job_message({**job, "topics": sorted(topics)}, taxonomy)
    text += "\n\nالتصنيف: " + (escape("، ".join(taxonomy.label(t) for t in sorted(topics)[:8])) or "غير مصنف")
    if counts := await db.reports(job["id"]):
        text += "\n\n<b>البلاغات:</b>\n" + "\n".join(f"{REPORT_REASONS[r]}: {n}" for r, n in counts.items())
    rows = [[button("✅ نشر", f"r:ok:{job['id']}", GREEN)]] if topics else []
    rows.append([button("🎯 تحديد التخصص", f"r:cat:{job['id']}"), button("❌ رفض", f"r:no:{job['id']}", RED)])
    return text, keyboard(*rows)


def picker(job_id: int, action: str, rest: list[str], taxonomy: Taxonomy) -> InlineKeyboardMarkup:
    """The same sector -> domain -> specialty path users follow."""
    if action == "cat" or action == "sec" and rest[0] not in taxonomy.sectors:  # or a button of an older menu
        action = "cat"
        buttons = [
            button(s.name, f"r:dom:{job_id}:{s.only.key}" if s.only else f"r:sec:{job_id}:{s.key}")
            for s in taxonomy.sectors.values()
        ]
        whole, back = [], f"r:card:{job_id}"
    elif action == "sec":
        buttons = [button(d.short, f"r:dom:{job_id}:{d.key}") for d in taxonomy.sectors[rest[0]].domains]
        whole, back = [], f"r:cat:{job_id}"
    else:
        domain = taxonomy.by_key[rest[0]]
        buttons = [button(s.name, f"r:set:{job_id}:{s.key}") for s in domain.children]
        whole = [button(f"{domain.short}: تخصص غير محدد", f"r:set:{job_id}:{domain.key}")]
        sector = taxonomy.sector(domain.key)
        back = f"r:cat:{job_id}" if sector.only else f"r:sec:{job_id}:{sector.key}"
    return keyboard(*(rows_of(buttons, 3) if action == "cat" else grid(buttons)), whole, [button("🔙 رجوع", back), button("❌ رفض", f"r:no:{job_id}", RED)])


def build_admin_router() -> Router:
    admin = Router()
    admin.message.filter(IsAdmin(), F.chat.type == "private")
    admin.callback_query.filter(IsAdmin())

    @admin.message(Command("stats", "admin"))
    async def stats(message: Message, db: Database):
        text, markup = await stats_card(db)
        await message.answer(text, reply_markup=markup, parse_mode="HTML")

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

    @admin.message(Command("check"))
    async def check(message: Message, bot: Bot, settings: Settings):
        await message.answer("🔍 بفحص...")
        await message.answer(report(await run_checks(bot, settings)))

    @admin.message(Command("broadcast"))
    async def broadcast(message: Message, bot: Bot, db: Database):
        source = message.reply_to_message
        if source is None:
            await message.answer("اكتب الرسالة هنا (نص أو صورة) زي ما عايزها توصل، وبعدها رد عليها بـ /broadcast")
            return
        try:
            await bot.copy_message(message.chat.id, message.chat.id, source.message_id)
        except TelegramBadRequest:
            await message.answer("النوع ده من الرسايل مينفعش يتبعت.")
            return
        text, markup = await broadcast_card(await db.draft_broadcast(message.chat.id, source.message_id), db)
        await message.answer(text, reply_markup=markup, parse_mode="HTML")

    @admin.callback_query(F.data.regexp(r"^b:(go|stop|card):\d{1,18}$"))
    async def broadcast_action(query: CallbackQuery, bot: Bot, db: Database):
        _, action, raw_id = query.data.split(":")
        if action == "go":
            await db.start_broadcast(int(raw_id))
        elif action == "stop":
            await db.stop_broadcast(int(raw_id))
        await ack(query)
        await show(query, bot, *await broadcast_card(int(raw_id), db))

    @admin.message(Command("review"))
    async def review(message: Message, db: Database, taxonomy: Taxonomy):
        job = await db.next_review()
        if job is None:
            await message.answer("مفيش إعلانات محتاجة مراجعة 👌")
            return
        text, markup = await review_card(job, db, taxonomy)
        await message.answer(text, reply_markup=markup, parse_mode="HTML")

    @admin.callback_query(F.data.in_({"a:stats", "a:growth", "a:review"}))
    async def panel(query: CallbackQuery, bot: Bot, db: Database, taxonomy: Taxonomy):
        await ack(query)
        if query.data == "a:growth":
            await show(query, bot, *await growth_card(db, taxonomy))
            return
        job = await db.next_review() if query.data == "a:review" else None
        await show(query, bot, *(await review_card(job, db, taxonomy) if job else await stats_card(db)))

    @admin.callback_query(F.data.startswith("r:"))
    async def review_action(query: CallbackQuery, bot: Bot, db: Database, taxonomy: Taxonomy):
        _, action, raw_id, *rest = query.data.split(":")
        job_id = int(raw_id)
        job = await db.review_job(job_id)
        if job is None:
            await ack(query, "الإعلان ده اتراجع خلاص.", alert=True)
            return
        if action in ("card", "cat", "sec", "dom"):
            text, markup = await review_card(job, db, taxonomy)
            if action != "card":
                markup = picker(job_id, action, rest, taxonomy)
            await show(query, bot, text, markup)
            await ack(query)
            return
        if action == "no":
            await db.reject(job_id)
            result = "❌ اترفض."
        else:
            topics = {rest[0]} if action == "set" and rest[0] in taxonomy.by_key else None
            count = await db.approve(job_id, topics)
            result = "اتراجع خلاص." if count is None else f"✅ اتنشر لـ {count} مستخدم."
        await ack(query, result)
        following = await db.next_review()
        if following is None:
            await show(query, bot, result + "\nخلصت المراجعة 👌", keyboard([button("📊 الأرقام", "a:stats")]))
        else:
            await show(query, bot, *await review_card(following, db, taxonomy))

    return admin
