"""The admin's side of the CV orders: read the answers and files, write the CV, send it to the user."""
import logging
import re
from html import escape

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardButton, Message

from .admin import IsAdmin
from .config import Settings
from .cvmake import HOME, LANGS, STATUS, Waiting, details, file_of, preview
from .db import Database
from .panel import PANEL
from .screens import BLUE, GREEN, MY, RED, View, button, keyboard
from .telegram import ack, show

log = logging.getLogger(__name__)
OPEN = ("new", "working")


def who(user_id: int, name: str | None, username: str | None) -> str:
    link = f'<a href="tg://user?id={user_id}">{escape((name or "").strip() or f"مشترك {user_id}")}</a>'
    return link + (f" @{username}" if username else "")


def order_card(o: dict) -> View:
    number = o["id"]
    text = (f"<b>📄 طلب CV #{number}</b> • {STATUS[o['status']]}\n\n"
            f"المشترك: {who(o['user_id'], o['name'], o['username'])}\n"
            f"اللغة: <b>{LANGS[o['data']['lang']]}</b> • اتدفع: {o['price']} ج\nالوقت: {o['day']}\n━━━━━━━━━━\n{preview(o['data'])}")
    phone = re.sub(r"\D", "", o["data"].get("phone") or "")
    phone = "2" + phone if re.fullmatch(r"01\d{9}", phone) else phone
    chat = [InlineKeyboardButton(text="💬 كلّمه واتساب", url=f"https://wa.me/{phone}")] if phone else []
    back = [button("📋 كل الطلبات", "a:o"), PANEL]
    if o["status"] not in OPEN:
        return text, keyboard(chat, back)
    return text, keyboard(
        [button("📤 سلّم الـ CV", f"a:o:give:{number}", GREEN)],
        [button("✍️ بدأت فيه", f"a:o:start:{number}", BLUE)] if o["status"] == "new" else [],
        [button("📎 الملفات والتفاصيل", f"a:o:files:{number}"), *chat],
        [button("❌ إلغاء ورجوع المبلغ", f"a:o:drop:{number}", RED)], back)


async def list_card(db: Database) -> View:
    orders = await db.cv_orders()
    text = f"<b>📋 طلبات الـ CV المفتوحة: {len(orders)}</b>\n\n" + ("الأقدم الأول. دوس على الطلب تفتحه." if orders else "مفيش طلبات دلوقتي 👌")
    return text, keyboard(
        *([button(f"#{o['id']} • {(o['name'] or '')[:24]} • {LANGS[o['lang']]} • {STATUS[o['status']][:2].strip()}", f"a:o:card:{o['id']}")]
          for o in orders),
        [button("🔄 تحديث", "a:o"), PANEL])


async def send_material(admin_id: int, o: dict, bot: Bot) -> None:
    """Every answer as one text file, ready to copy from, and the files of the user."""
    text = "\r\n\r\n".join(f"{heading}:\r\n" + "\r\n".join(lines) for heading, lines in details(o["data"]))
    await bot.send_document(admin_id, BufferedInputFile(f"\ufeff{text}".encode(), f"CV_{o['id']}.txt"),
                            caption=f"📄 تفاصيل طلب #{o['id']}")
    for file in o["data"].get("files") or []:
        send = bot.send_document if file["kind"] == "document" else bot.send_photo
        try:
            await send(admin_id, file["id"], caption=f"طلب #{o['id']}: {file['name']}")
        except TelegramAPIError as e:
            log.warning("a file of order %s was not sent: %s", o["id"], e)
            await bot.send_message(admin_id, f"⚠️ مقدرتش أبعت ملف من طلب #{o['id']}: {file['name']}")


async def announce(order_id: int, bot: Bot, db: Database, settings: Settings) -> None:
    o = await db.cv_order(order_id)
    text, markup = order_card(o)
    for admin_id in settings.admin_ids:
        try:
            await bot.send_message(admin_id, f"🔔 <b>طلب جديد</b>\n\n{text}", reply_markup=markup, parse_mode="HTML")
            await send_material(admin_id, o, bot)
        except TelegramAPIError as e:
            log.warning("could not show admin %s an order: %s", admin_id, e)


async def tell(user_id: int, text: str, bot: Bot, *rows: list) -> bool:
    try:
        await bot.send_message(user_id, text, reply_markup=keyboard(*rows), parse_mode="HTML")
        return True
    except TelegramAPIError as e:
        log.warning("could not tell user %s of an order: %s", user_id, e)
        return False


async def send_files(user_id: int, files: list, bot: Bot) -> None:
    for file in files:
        if isinstance(file, list):  # delivered by an older version: [chat, message]
            await bot.copy_message(user_id, *file)
        elif file["kind"] == "photo":
            await bot.send_photo(user_id, file["id"])
        else:
            await bot.send_document(user_id, file["id"])


# ---- the user's own orders ----

async def my_orders(user_id: int, db: Database) -> View:
    orders = await db.cv_orders(user_id)
    if not orders:
        return ("<b>📦 طلباتي</b>\n\nلسه معندكش طلبات. أول ما تطلب CV هتلاقيه هنا، وترجعله في أي وقت.",
                keyboard([button("📄 اطلب CV احترافي", "mk", GREEN)], [HOME]))
    return "<b>📦 طلباتي</b>\n\nدوس على الطلب تشوف حالته، أو تستلم الـ CV تاني.", keyboard(
        *([button(f"#{o['id']} • {LANGS[o['lang']]} • {STATUS[o['status']]}", f"my:{o['id']}", GREEN if o["status"] == "done" else None)]
          for o in orders),
        [button("🆕 طلب جديد", "mk"), HOME])


def my_order(o: dict) -> View:
    number = o["id"]
    text = (f"<b>📄 طلب CV #{number}</b>\n\nالحالة: <b>{STATUS[o['status']]}</b>\nاللغة: {LANGS[o['data']['lang']]}\n"
            f"السعر: {o['price']} ج\nالتاريخ: {o['day']}\n\n")
    has_files = bool(o["files"]) and o["status"] != "cancelled"
    if o["status"] == "cancelled":
        text += "الطلب اتلغى، وتمنه رجع لرصيدك."
    elif o["status"] in OPEN:
        text += "الفريق شغال على التعديل. تقدر تستلم النسخة اللي فاتت لحد ما يخلص." if has_files else "أول ما يخلص هيوصلك هنا في البوت."
    else:
        text += "الـ CV محفوظ عندنا، واستلمه تاني وقت ما تحب."
    return text, keyboard(
        [button("📥 ابعتلي الـ CV", f"my:get:{number}", GREEN)] if has_files else [],
        [button("✏️ عايز تعديل", f"cvfix:{number}")] if o["status"] == "done" else [],
        [button("🔙 طلباتي", "my"), HOME])


async def deliver(o: dict, bot: Bot, db: Database) -> str:
    """Send the finished files on. The order is done only when they all arrived."""
    if not o["result"]:
        return "ابعت الملفات الأول."
    if not await db.move_order(o["id"], OPEN, "done"):  # first, so that a double tap sends once
        return "الطلب ده اتقفل خلاص."
    try:
        await send_files(o["user_id"], o["result"], bot)
    except TelegramAPIError as e:
        log.warning("order %s was not delivered: %s", o["id"], e)
        await db.move_order(o["id"], ("done",), "working")
        return "❌ الملفات موصلتش. ممكن المشترك يكون حظر البوت. كلّمه واتساب، والطلب لسه مفتوح."
    await db.keep_files(o["id"])
    await tell(o["user_id"], f"<b>🎉 الـ CV بتاعك جاهز</b>\n\nطلب #{o['id']} فوق، من شغل فريقنا مخصوص ليك.\n\nقدّم بيه وإنت واثق، وبالتوفيق! 🚀\n\nلو ضاع منك في أي وقت، هتلاقيه في «📦 طلباتي».", bot,
               [button("✏️ عايز تعديل", f"cvfix:{o['id']}")], [button(MY, "my"), HOME])
    await db.forget_orders()
    return f"✅ طلب #{o['id']} اتسلم للمشترك."


def build_orders_router() -> Router:
    router = Router()
    router.message.filter(F.chat.type == "private")
    admin = Router()
    admin.message.filter(IsAdmin())
    admin.callback_query.filter(IsAdmin())
    router.include_router(admin)

    def giving(number: int, count: int) -> View:
        text = f"📤 <b>تسليم طلب #{number}</b>\n\n"
        text += f"استلمت {count} ملف. ابعت غيره، أو سلّم للمشترك." if count else "ابعت هنا ملفات الـ CV اللي عملتها (PDF أو Word)."
        return text, keyboard(
            [button("✅ سلّم للمشترك", f"a:o:send:{number}", GREEN)] if count else [],
            [button("🗑 ابدأ من الأول", f"a:o:give:{number}")] if count else [], [button("❌ إلغاء", f"a:o:card:{number}")])

    @admin.message(Command("orders"))
    async def all_orders(message: Message, db: Database):
        text, markup = await list_card(db)
        await message.answer(text, reply_markup=markup, parse_mode="HTML")

    @admin.message(Waiting("give"))
    async def finished_file(message: Message, db: Database, waiting: str):
        number = int(waiting.split(":")[1])
        if file := file_of(message):
            count = await db.order_file(number, file)
        else:
            count = len((await db.cv_order(number))["result"])
        text, markup = giving(number, count)
        await message.answer(text, reply_markup=markup, parse_mode="HTML")

    @admin.callback_query(F.data.regexp(r"^a:o(:(card|start|files|give|send|drop|drop!):\d{1,18})?$"))
    async def press(query: CallbackQuery, bot: Bot, db: Database):
        uid = query.from_user.id
        await db.user(uid)
        _, _, action, raw_id = [*query.data.split(":"), "", ""][:4]
        await db.wait_for(uid, None)
        o = await db.cv_order(int(raw_id)) if raw_id else None
        note = None
        if o is None:
            view = await list_card(db)
        elif action == "files":
            await ack(query)
            await send_material(uid, o, bot)
            return
        elif action in ("give", "drop") and o["status"] in OPEN:
            if action == "give":
                await db.order_file(o["id"], None)
                await db.wait_for(uid, f"give:{o['id']}")
                view = giving(o["id"], 0)
            else:
                view = (f"❌ نلغي طلب #{o['id']} ونرجّع {o['price']} ج لرصيد المشترك؟",
                        keyboard([button("❌ أيوه، الغيه", f"a:o:drop!:{o['id']}", RED)], [button("🔙 لا", f"a:o:card:{o['id']}")]))
        else:
            if action == "start" and await db.move_order(o["id"], ("new",), "working"):
                note = "✍️ المشترك اتبلّغ إنك بدأت"
                await tell(o["user_id"], f"✍️ فريق العمل بدأ يكتب الـ CV بتاعك (طلب #{o['id']}). هيوصلك هنا أول ما يخلص.", bot, [HOME])
            elif action == "send":
                note = await deliver(o, bot, db)
            elif action == "drop!":
                back = await db.cancel_order(o["id"])
                note = "الطلب ده اتقفل خلاص، أو مبلغه رجع قبل كده."
                if back:
                    note = f"↩️ اتلغى، و{back['price']} ج رجعوا لرصيده."
                    await tell(back["user_id"], f"↩️ طلب الـ CV #{o['id']} اتلغى، و<b>{back['price']} ج</b> رجعوا لرصيدك.", bot,
                               [button("💎 محفظتي", "pay"), HOME])
                    await db.forget_orders()
            view = order_card(await db.cv_order(o["id"]))
        await ack(query, note, alert=bool(note) and note.startswith(("❌", "الطلب", "ابعت")))
        await show(query, bot, *view)

    @router.message(Command("orders"))
    async def orders(message: Message, db: Database):
        await db.user(message.from_user.id)
        text, markup = await my_orders(message.from_user.id, db)
        await message.answer(text, reply_markup=markup, parse_mode="HTML")

    @router.callback_query(F.data.regexp(r"^my(:(get:)?\d{1,18})?$"))
    async def mine(query: CallbackQuery, bot: Bot, db: Database):
        uid, parts = query.from_user.id, query.data.split(":")
        await db.user(uid)
        await db.wait_for(uid, None)
        o = await db.cv_order(int(parts[-1])) if len(parts) > 1 else None
        if o is None or o["user_id"] != uid:
            await ack(query)
            await show(query, bot, *await my_orders(uid, db))
        elif len(parts) == 2 or not o["files"] or o["status"] == "cancelled":
            await ack(query)
            await show(query, bot, *my_order(o))
        else:
            await ack(query, "📥 بيتبعت دلوقتي")
            try:
                await send_files(uid, o["files"], bot)
            except TelegramAPIError as e:
                log.warning("the files of order %s were not sent again: %s", o["id"], e)
                await tell(uid, "⚠️ مقدرتش أبعت الملف دلوقتي. جرّب تاني بعد شوية، ولو فضل كده ابعتلنا من /paysupport", bot,
                           [button("🔙 طلباتي", "my"), HOME])
                return
            await tell(uid, f"📄 الـ CV بتاعك من طلب #{o['id']} فوق.", bot,
                       [button("✏️ عايز تعديل", f"cvfix:{o['id']}")] if o["status"] == "done" else [], [button("🔙 طلباتي", "my"), HOME])

    # ---- the user asks for a change after delivery ----

    async def own_done(user_id: int, number: int, db: Database) -> bool:
        o = await db.cv_order(number)
        return bool(o) and o["user_id"] == user_id and o["status"] == "done"

    @router.callback_query(F.data.regexp(r"^cvfix:\d{1,18}$"))
    async def ask_change(query: CallbackQuery, bot: Bot, db: Database):
        uid, number = query.from_user.id, int(query.data.split(":")[1])
        if not await own_done(uid, number, db):
            await ack(query, "طلبك مفتوح، وبنشتغل عليه.", alert=True)
            return
        await ack(query)
        await db.wait_for(uid, f"fix:{number}")
        await bot.send_message(uid, "✏️ اكتب التعديل اللي عايزه في رسالة واحدة.", reply_markup=keyboard([button("❌ إلغاء", "home")]))

    @router.message(Waiting("fix"))
    async def change(message: Message, bot: Bot, db: Database, settings: Settings, waiting: str):
        uid, number = message.from_user.id, int(waiting.split(":")[1])
        await db.wait_for(uid, None)
        if not await own_done(uid, number, db) or not await db.move_order(number, ("done",), "working"):
            return
        for admin_id in settings.admin_ids:
            try:
                await bot.send_message(
                    admin_id, f"✏️ <b>تعديل مطلوب في طلب #{number}</b> من {who(uid, message.from_user.full_name, message.from_user.username)}:",
                    parse_mode="HTML", reply_markup=keyboard([button("📄 افتح الطلب", f"a:o:card:{number}", BLUE)]))
                await bot.copy_message(admin_id, message.chat.id, message.message_id)
            except TelegramAPIError as e:
                log.warning("could not message admin %s: %s", admin_id, e)
        await message.answer("✅ التعديل وصل لفريق العمل، وهيوصلك هنا أول ما يخلص.", reply_markup=keyboard([HOME]))

    return router
