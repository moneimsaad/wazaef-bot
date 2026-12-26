"""Commands and review screens for admins."""
from html import escape

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import BaseFilter, Command, CommandObject
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    CopyTextButton,
    ForceReply,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    Message,
)

from . import cv
from .check import report, run_checks
from .config import Settings
from .db import INVITES_PER_DAY, Database
from .groups import read_groups
from .ingest import Post, ingest
from .invite import card, channel_of
from .places import PLACES
from .render import REPORT_REASONS, job_message
from .screens import BLUE, GREEN, RED, button, grid, rows_of, keyboard
from .taxonomy import Taxonomy
from .telegram import ack, bot_name, show

REASONS = {"no_topic": "التخصص مش واضح", "no_contact": "مفيش وسيلة تواصل", "rules": "ممكن يكون مخالف لقواعد النشر",
           "reports": "المشتركين بلّغوا عنه"}
ADMIN_COMMANDS = [
    BotCommand(command="stats", description="أدمن: الأرقام"),
    BotCommand(command="users", description="أدمن: المشتركين"),
    BotCommand(command="links", description="أدمن: لينك لكل جروب"),
    BotCommand(command="invite", description="أدمن: كارت الاشتراك في القناة"),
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
    return text, keyboard(review, [button("👥 المشتركين", "a:users:all:0"), button("📢 كارت القناة", "a:invite")],
                          [button("💳 الدفع والمحفظة" + (f" ({s['topups']})" if s["topups"] else ""), "a:pay", BLUE if s["topups"] else None)],
                          [button("📄 طلبات الـ CV" + (f" ({s['orders']})" if s["orders"] else ""), "a:o", BLUE if s["orders"] else None)],
                          [button("🎯 متابعة كل المجالات", "a:follow")],
                          [button("🔗 لينكات الجروبات", "a:links:0"), button("🔥 إعلان الـ CV", "a:cv")],
                          [button("📈 الطلب والمصادر", "a:growth"), button("🔄 تحديث", "a:stats")])


async def follow_card(user_id: int, db: Database):
    on = (await db.user(user_id))["follow_all"]
    domains = {t.split(".")[0] for t in await db.topics(user_id)}
    return (
        "<b>🎯 متابعة كل المجالات</b>\n\n"
        "أي مجال مشترك يختاره بيتضاف لحسابك إنت كمان كله، ووظايفه بتوصلك.\n\n"
        f"<b>الحالة:</b> {'🟢 شغالة' if on else '⏸ متوقفة'}\n"
        f"<b>في حسابك:</b> {len(domains)} مجال\n\n"
        "<i>المجال اللي تشيله من «تخصصاتي» مبيرجعش تاني. ومحافظتك وخبرتك ونوع الشغل بيفلتروا الوظايف عندك زي أي مشترك.</i>",
        keyboard([button("⏸ وقّفها", "a:follow:turn", RED) if on else button("▶️ شغّلها", "a:follow:turn", GREEN)],
                 [button("🎯 تخصصاتي", "mine"), button("🔙 الأرقام", "a:stats")]),
    )


SHARED = "مشاركة وظيفة من مشترك"
ASK_NAME = "🔗 ابعت اسم الجروب ولينكه، زي:\nوظائف القاهرة - https://www.facebook.com/groups/123/\n\nممكن كذا جروب، كل واحد في سطر. أو الاسم بس لو مش جروب فيسبوك."
LINKS_PAGE = 10


async def links_card(page: int, db: Database, best_first: bool = False):
    links, here = await db.links(best_first=best_first), "top" if best_first else "links"
    pages = max(1, -(-len(links) // LINKS_PAGE))
    page = min(page, pages - 1)
    shown = links[page * LINKS_PAGE:(page + 1) * LINKS_PAGE]
    lines = [f"<b>{x['code']}</b> • {escape(x['name'])}: <b>{x['joined']}</b> (النهارده {x['today']})" for x in shown]
    text = f"<b>🔗 لينكات الجروبات</b>: {len(links)}" + (f" (صفحة {page + 1} من {pages})" if pages > 1 else "") + "\n\n" + (
        "\n".join(lines) or "اعمل لينك لكل جروب، وانشره في تعليقاتك هناك بس. اللي يدخل منه بيتسجل باسم الجروب."
    )
    pager = []
    if page:
        pager.append(button("◀️ اللي قبل", f"a:{here}:{page - 1}"))
    if page + 1 < pages:
        pager.append(button("اللي بعد ▶️", f"a:{here}:{page + 1}"))
    return text, keyboard(
        [button("🆕 لينك جديد", "a:newlink", GREEN)], *grid([button(f"{x['code']} • {x['name'][:36]}", f"a:link:{x['id']}") for x in shown]),
        pager,
        [button("🔢 رتّب بالرقم", "a:links:0") if best_first else button("🏆 الأكتر مشتركين", "a:top:0"),
         button("🔙 الأرقام", "a:stats")],
    )


async def link_card(link_id: int, bot: Bot, db: Database):
    found = await db.links(link_id)
    if not found:
        return await links_card(0, db)
    x, url = found[0], f"https://t.me/{await bot_name(bot)}?start={found[0]['code']}"
    text = (
        f"<b>🔗 {x['code']} • {escape(x['name'])}</b>\n\n<code>{url}</code>\n\n"
        f"<b>مشتركين جداد: {x['joined']}</b>\n"
        f"آخر 24 ساعة: {x['today']}\n"
        f"آخر 7 أيام: {x['week']}\n\n"
        f"اختاروا تخصص: {x['chose']}\n"
        f"نشطين دلوقتي: {x['active']}\n"
        f"في القناة: {x['inside']}\n"
        f"مرات الضغط على «ابدأ»: {x['starts']}\n\n"
        f"<i>اتعمل يوم {x['day']}. اللي كان مشترك قبل كده مبيتحسبش مشترك جديد.</i>"
    )
    return text, keyboard(
        [InlineKeyboardButton(text="📋 انسخ اللينك", copy_text=CopyTextButton(text=url), style=BLUE)],
        [button("🔄 تحديث", f"a:link:{x['id']}"), button("🗑 شيله", f"a:unlink:{x['id']}", RED)],
        [button("🔙 اللينكات", "a:links:0")],
    )


PEOPLE_PAGE = 10
PEOPLE_NAMES = {"all": "👥 الكل", "in": "📢 في القناة", "out": "🚫 مش في القناة", "gone": "⏸ وقفوا"}


def person(user, taxonomy: Taxonomy, origins: dict[str, str]) -> str:
    """Two lines about one subscriber. The name opens their chat."""
    name = escape((user["name"] or "").strip() or f"مشترك {user['id']}")
    line = f'<b><a href="tg://user?id={user["id"]}">{name}</a></b>'
    if user["username"]:
        line += f" @{user['username']}"
    domains = list(dict.fromkeys(t.split(".")[0] for t in user["topics"]))
    fields = "، ".join(escape(taxonomy.by_key[d].short) for d in domains[:3] if d in taxonomy.by_key)
    if len(domains) > 3:
        fields += f" +{len(domains) - 3}"
    where = PLACES.label(user["places"][:3]) + (f" +{len(user['places']) - 3}" if len(user["places"]) > 3 else "")
    member = {True: "📢 في القناة", False: "🚫 مش في القناة", None: "❔ لسه متفحصش"}[user["in_channel"]]
    state = {"active": member, "stopped": "⏸ موقّف الوظايف", "blocked": "⛔ حظر البوت"}[user["state"]]
    origin = f"\nجه من: {escape(origins.get(user['source'], user['source']))}" if user["source"] else ""
    return f"{line}\n{state} • {fields or 'من غير تخصص'} • {where or 'كل المحافظات'} • من {user['day']}{origin}"


async def people_card(which: str, page: int, db: Database, taxonomy: Taxonomy, text: str = ""):
    total, users = await db.people(which, page, PEOPLE_PAGE, text)
    pages = max(1, -(-total // PEOPLE_PAGE))
    if page >= pages:  # the list got shorter since the button was made
        return await people_card(which, pages - 1, db, taxonomy, text)
    title = f"🔍 نتيجة «{escape(text[:40])}»" if text else PEOPLE_NAMES[which]
    origins = {"share": SHARED, **await db.link_names()}
    lines = [f"{page * PEOPLE_PAGE + i}. {person(u, taxonomy, origins)}" for i, u in enumerate(users, 1)]
    body = f"<b>{title}</b>: {total}" + (f" (صفحة {page + 1} من {pages})" if pages > 1 and not text else "")
    body += "\n\n" + ("\n\n".join(lines) or "مفيش حد هنا.")
    if text and total > len(users):
        body += f"\n\nدول أول {len(users)}. اكتب اسم أدق."
    elif not text:
        body += "\n\n<i>دوس على الاسم تفتح الشات. للبحث: /users واسم الشخص</i>"
    pager = []
    if not text and page:
        pager.append(button("◀️ اللي قبل", f"a:users:{which}:{page - 1}"))
    if not text and page + 1 < pages:
        pager.append(button("اللي بعد ▶️", f"a:users:{which}:{page + 1}"))
    filters = [button(name, f"a:users:{key}:0", BLUE if key == which and not text else None)
               for key, name in PEOPLE_NAMES.items()]
    return body, keyboard(pager, filters[:2], filters[2:], [button("🔙 الأرقام", "a:stats")])


async def invite_card(db: Database, settings: Settings):
    channel, per_day, s = channel_of(settings), await db.option("invites", INVITES_PER_DAY), await db.invite_stats()
    if channel is None:
        return ("مفيش قناة عامة. حط ‎@اسم_القناة في SOURCE_CHANNELS.", keyboard([button("🔙 الأرقام", "a:stats")]))
    text = (
        "<b>📢 كارت الاشتراك في القناة</b>\n\n"
        f"بيتبعت للمشتركين في البوت اللي مش في @{channel}، من 10 الصبح لـ 10 بالليل. "
        "أول ما الواحد يشترك بيبطل يوصله، والكارت الجديد بيمسح اللي قبله.\n\n"
        f"<b>الحالة:</b> {f'🟢 {per_day} في اليوم' if per_day else '⏸ متوقف'}\n\n"
        f"في القناة: {s['inside']}\n"
        f"مش في القناة: {s['outside']}\n"
        f"لسه متفحصوش: {s['unknown']}\n"
        f"وصلهم الكارت: {s['invited']}، منهم {s['won']} في القناة دلوقتي"
    )
    times = [button(f"✅ {n}" if n == per_day else str(n), f"a:invites:{n}", GREEN if n == per_day else None)
             for n in (1, 2, 3, 4, 6)]
    switch = [button("⏸ وقف الكارت", "a:invites:0", RED)] if per_day else []
    return text + "\n\nكام مرة في اليوم؟", keyboard(
        times, switch, [button("👁 شوف الكارت", "a:sample")], [button("🔙 الأرقام", "a:stats")]
    )


async def growth_card(db: Database, taxonomy: Taxonomy):
    demand = [
        f"• {taxonomy.by_key[r['domain']].name}: {r['users']} مشترك، {r['jobs']} وظيفة"
        for r in await db.demand() if r["domain"] in taxonomy.by_key
    ]
    names = {None: "دخلوا مباشرة", "share": SHARED, **await db.link_names()}
    sources = [f"• {escape(names.get(r['source'], r['source']))}: {r['users']}" for r in await db.sources()]
    text = (
        "<b>📈 الطلب والمصادر</b>\n\n"
        "<b>أكتر المجالات طلبًا</b> (والوظايف آخر 7 أيام)\n" + ("\n".join(demand) or "لسه مفيش") +
        "\n\n<b>المشتركين الجداد جم منين</b> (آخر 30 يوم)\n" + ("\n".join(sources) or "لسه مفيش") +
        "\n\n<i>عشان تقيس إعلان، اعمله لينك من «لينكات الجروبات»</i>"
    )
    return text, keyboard([button("🔗 لينكات الجروبات", "a:links:0")], [button("🔙 الأرقام", "a:stats")])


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

    @admin.message(Command("users"))
    async def people(message: Message, command: CommandObject, db: Database, taxonomy: Taxonomy):
        text, markup = await people_card("all", 0, db, taxonomy, (command.args or "").strip().lstrip("@"))
        await message.answer(text, reply_markup=markup, parse_mode="HTML")

    @admin.callback_query(F.data.regexp(r"^a:users:(all|in|out|gone):\d{1,6}$"))
    async def people_page(query: CallbackQuery, bot: Bot, db: Database, taxonomy: Taxonomy):
        _, _, which, page = query.data.split(":")
        await ack(query)
        await show(query, bot, *await people_card(which, int(page), db, taxonomy))

    async def new_link(message: Message, bot: Bot, db: Database, name: str) -> None:
        if groups := read_groups(name):
            ids = [await db.add_link(*group) for group in groups]
            if len(ids) > 1:
                text, markup = await links_card(0, db)
                await message.answer(f"✅ اتسجل {len(ids)} جروب.\n\n{text}", reply_markup=markup, parse_mode="HTML")
                return
        else:
            ids = [await db.add_link(" ".join(name.split())[:60])]
        text, markup = await link_card(ids[0], bot, db)
        await message.answer(text, reply_markup=markup, parse_mode="HTML")

    @admin.message(Command("links", "link"))
    async def links(message: Message, command: CommandObject, bot: Bot, db: Database):
        if command.args and command.args.strip():
            await new_link(message, bot, db, command.args)
            return
        text, markup = await links_card(0, db)
        await message.answer(text, reply_markup=markup, parse_mode="HTML")

    @admin.message(F.reply_to_message.text == ASK_NAME, F.text, ~F.text.startswith("/"))
    async def link_name(message: Message, bot: Bot, db: Database):
        if message.text.strip():
            await new_link(message, bot, db, message.text)

    @admin.callback_query(F.data == "a:newlink")
    async def ask_link(query: CallbackQuery, bot: Bot):
        await ack(query)
        await bot.send_message(
            query.from_user.id, ASK_NAME, reply_markup=ForceReply(input_field_placeholder="مثلًا: وظائف القاهرة")
        )

    @admin.callback_query(F.data.regexp(r"^a:(links|top|link|unlink):\d{1,8}$"))
    async def link_action(query: CallbackQuery, bot: Bot, db: Database):
        _, action, number = query.data.split(":")
        if action == "unlink":
            await db.hide_link(int(number))
        await ack(query, "اتشال من القايمة" if action == "unlink" else None)
        view = await link_card(int(number), bot, db) if action == "link" else await links_card(
            int(number) if action in ("links", "top") else 0, db, action == "top")
        await show(query, bot, *view)

    @admin.message(Command("invite"))
    async def invite(message: Message, db: Database, settings: Settings):
        text, markup = await invite_card(db, settings)
        await message.answer(text, reply_markup=markup, parse_mode="HTML")

    @admin.callback_query(F.data.regexp(r"^a:(invite|invites:[012346])$"))
    async def invite_action(query: CallbackQuery, bot: Bot, db: Database, settings: Settings):
        if query.data != "a:invite":
            await db.set_option("invites", int(query.data[-1]))
        await ack(query)
        await show(query, bot, *await invite_card(db, settings))

    @admin.callback_query(F.data == "a:sample")
    async def sample(query: CallbackQuery, bot: Bot, db: Database, settings: Settings):
        await ack(query)
        if channel := channel_of(settings):
            text, markup = card(channel, 0, await db.jobs_today())
            await bot.send_message(query.from_user.id, text, reply_markup=markup, parse_mode="HTML",
                                   link_preview_options=LinkPreviewOptions(is_disabled=True))

    @admin.callback_query(F.data.in_({"a:follow", "a:follow:turn"}))
    async def follow(query: CallbackQuery, bot: Bot, db: Database):
        uid = query.from_user.id
        if query.data == "a:follow:turn":
            await db.user(uid)
            await db.toggle_follow_all(uid)
        await ack(query)
        await show(query, bot, *await follow_card(uid, db))

    @admin.callback_query(F.data == "a:cv")
    async def cv_panel(query: CallbackQuery, bot: Bot, db: Database):
        await ack(query)
        await show(query, bot, *cv.admin_screen(*await db.cv_asked(), await bot_name(bot)))

    @admin.callback_query(F.data == "a:cvsend")
    async def cv_announce(query: CallbackQuery, bot: Bot, db: Database):
        """Show the announcement; it goes out only after the usual broadcast confirmation."""
        await ack(query)
        admin_id = query.from_user.id
        sent = await cv.send_poster(bot, admin_id, cv.TEXT, cv.buttons(False, await bot_name(bot), home=False))
        text, markup = await broadcast_card(await db.draft_broadcast(admin_id, sent.message_id, "cv"), db)
        await bot.send_message(admin_id, text, reply_markup=markup, parse_mode="HTML")

    @admin.callback_query(F.data.in_({"a:cvpost", "a:cvpost:go"}))
    async def cv_post(query: CallbackQuery, bot: Bot, settings: Settings):
        """The announcement in the channel: shown first, then posted when confirmed."""
        channel, username = channel_of(settings), await bot_name(bot)
        if not channel or not username:
            await ack(query, "مفيش قناة عامة في SOURCE_CHANNELS.", alert=True)
            return
        await ack(query)
        back = [button("🔙 إعلان الـ CV", "a:cv")]
        if query.data == "a:cvpost":
            await cv.send_poster(bot, query.from_user.id, cv.CHANNEL_TEXT, cv.channel_buttons(username))
            await bot.send_message(
                query.from_user.id, f"ده شكل البوست. أنشره في @{channel}؟",
                reply_markup=keyboard([button("✅ انشر في القناة", "a:cvpost:go", GREEN)], back),
            )
            return
        await show(query, bot, "⏳ بينشر...")  # takes the button away, so a double tap posts once
        try:
            post = await cv.send_poster(bot, f"@{channel}", cv.CHANNEL_TEXT, cv.channel_buttons(username))
        except (TelegramBadRequest, TelegramForbiddenError):
            await show(query, bot, "❌ مقدرتش أنشر. اتأكد إن البوت أدمن في القناة وليه صلاحية النشر.", keyboard(back))
            return
        await show(query, bot, f"✅ اتنشر: https://t.me/{channel}/{post.message_id}", keyboard(back))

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
