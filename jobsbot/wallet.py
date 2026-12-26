"""The wallet: a balance in pounds, charged by a transfer that an admin confirms or by Telegram Stars."""
import logging
import re
from html import escape

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    CopyTextButton,
    InlineKeyboardButton,
    LabeledPrice,
    Message,
    PreCheckoutQuery,
    TransactionPartnerUser,
)

from .admin import IsAdmin
from .config import Settings
from .cvmake import Waiting
from .db import Database
from .orders import who
from .screens import BLUE, GREEN, RED, View, button, keyboard
from .telegram import ack, show

log = logging.getLogger(__name__)
AMOUNTS = (99, 199, 300)  # the prices of a CV, and more
METHODS = {"wallet": "📱 محفظة (فودافون كاش، أورنج، اتصالات، WE)", "instapay": "🏦 إنستاباي"}
SHORT = {"wallet": "محفظة", "instapay": "إنستاباي"}
KINDS = {"cash": "شحن بتحويل", "stars": "شحن بالنجوم", "cv": "طلب CV", "refund": "نجوم رجعتلك", "back": "رجوع تمن CV"}
STARS = "stars"  # option: how many Stars buy 100 pounds of balance. 0 = off
PAGE = 10
# Used on the first start only. After that the admin panel decides: a changed or stopped account stays so.
PAY_TO = {"wallet": "01159761059", "instapay": "moneimbadr1@instapay https://ipn.eg/S/moneimbadr1/instapay/5NXDKn"}
HOME = button("🏠 الرئيسية", "home")
SUPPORT = "🙋 اكتب مشكلتك في رسالة واحدة، وهتوصل للإدارة ويردوا عليك."
TERMS = (
    "<b>شروط الدفع</b>\n\n"
    "• الرصيد بالجنيه، وبيتصرف جوه البوت بس.\n"
    "• التحويل بيتضاف بعد ما الإدارة تراجعه.\n"
    "• الـ CV بيكتبه فريق العمل، وبيوصلك هنا في البوت أول ما يخلص.\n"
    "• لو الطلب اتلغى من عندنا، تمنه بيرجع لرصيدك.\n"
    "• أي مشكلة في الدفع: /paysupport"
)


def stars_for(amount: int, per_hundred: int) -> int:
    return -(-amount * per_hundred // 100)


def entry_line(entry) -> str:
    sign = "\u200e" + ("+" if entry["amount"] > 0 else "−")  # the mark keeps the sign on the left of the number
    return f"<b>{sign}{abs(entry['amount'])} ج</b> • {KINDS[entry['kind']]} • {entry['day']}"


# ---- the user's screens ----

async def wallet_screen(user_id: int, db: Database) -> View:
    entries = (await db.entries(user_id, 3))[:3]
    text = f"<b>💎 محفظتي</b>\n\nالرصيد المتاح: <b>{await db.balance(user_id)} ج</b>\n\n<b>آخر المعاملات</b>\n"
    return text + ("\n".join(map(entry_line, entries)) or "لسه مفيش."), keyboard(
        [button("⚡ شحن الرصيد", "pay:top", GREEN)], [button("📜 سجل المعاملات", "pay:log:0")],
        [button("📄 اطلب CV", "mk"), HOME])


async def log_screen(user_id: int, page: int, db: Database) -> View:
    entries = await db.entries(user_id, PAGE, page)
    pager = [button("◀️ الأحدث", f"pay:log:{page - 1}")] if page else []
    if len(entries) > PAGE:
        pager.append(button("الأقدم ▶️", f"pay:log:{page + 1}"))
    return ("<b>📜 سجل المعاملات</b>\n\n" + ("\n".join(map(entry_line, entries[:PAGE])) or "لسه مفيش."),
            keyboard(pager, [button("🔙 محفظتي", "pay"), HOME]))


async def methods_screen(db: Database) -> View:
    accounts, stars = await db.pay_to(), await db.option(STARS, 0)
    rows = [[button(name, f"pay:m:{key}", BLUE)] for key, name in METHODS.items() if key in accounts]
    if stars:
        rows.append([button("⭐ نجوم تليجرام (فوري)", "pay:m:stars", BLUE)])
    if not rows:
        return "⏳ الشحن لسه بيتجهز. جرّب بعد شوية.", keyboard([button("🔙 محفظتي", "pay"), HOME])
    return "<b>⚡ شحن الرصيد</b>\n\nاختار طريقة الدفع:", keyboard(*rows, [button("🔙 محفظتي", "pay"), HOME])


async def amounts_screen(method: str, db: Database) -> View:
    stars = await db.option(STARS, 0) if method == "stars" else 0
    buttons = [button(f"{a} ج" + (f" = {stars_for(a, stars)} ⭐" if stars else ""), f"pay:a:{method}:{a}", BLUE) for a in AMOUNTS]
    return "<b>⚡ شحن الرصيد</b>\n\nهتشحن بكام؟", keyboard(*([b] for b in buttons), [button("🔙 رجوع", "pay:top"), HOME])


def read_account(method: str, text: str) -> str | None:
    """What the admin typed, or the whole message InstaPay makes for sharing: "address" or "address link"."""
    if method == "wallet":
        found = re.search(r"(?<!\d)01\d{9}(?!\d)", text.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")).replace(" ", ""))
        return found[0] if found else None
    address = re.search(r"[\w.-]+@instapay\b", text, re.ASCII | re.IGNORECASE)
    link = re.search(r"https://ipn\.eg/[\w./-]+", text, re.ASCII)
    return " ".join(m[0] for m in (address, link) if m) if address else None


def transfer_screen(method: str, amount: int, account: str) -> View:
    account, _, link = account.partition(" ")
    where = "الرقم ده من أي محفظة" if method == "wallet" else "حساب إنستاباي ده"
    return (
        f"<b>{METHODS[method]}</b>\n\n"
        f"1️⃣ حوّل <b>{amount} جنيه</b> على {where}:\n<code>{escape(account)}</code>\n\n"
        "2️⃣ خد صورة للشاشة بعد التحويل.\n\n"
        "3️⃣ دوس «حوّلت» وابعت البيانات.",
        keyboard([InlineKeyboardButton(text="📋 انسخ الرقم" if method == "wallet" else "📋 انسخ الحساب",
                                       copy_text=CopyTextButton(text=account))],
                 [InlineKeyboardButton(text="🏦 افتح إنستاباي", url=link)] if link else [],
                 [button("✅ حوّلت", f"pay:sent:{method}:{amount}", GREEN)], [button("🔙 رجوع", f"pay:m:{method}"), HOME]),
    )


CANCEL = keyboard([button("❌ إلغاء", "pay"), HOME])


async def after_charge(user_id: int, amount: int, bot: Bot, db: Database) -> None:
    """Tell the user, and lead back to a CV that waits for the payment."""
    cv = await db.cv(user_id)
    ready = cv and cv["data"].get("done")
    await bot.send_message(
        user_id, f"✅ <b>اتضاف {amount} ج لرصيدك</b>\n\nرصيدك دلوقتي: {await db.balance(user_id)} ج", parse_mode="HTML",
        reply_markup=keyboard([button("🚀 كمّل طلب الـ CV", "mk:make", GREEN) if ready else button("📄 اطلب CV", "mk", GREEN)],
                              [button("💎 محفظتي", "pay"), HOME]))


# ---- the admin's screens ----

def topup_card(t) -> tuple[str, object]:
    warn = "\n\n🚨 <b>الصورة دي اتبعتت قبل كده في طلب تاني!</b>" if t["same_photo"] else ""
    return (
        f"<b>💰 طلب شحن #{t['id']}</b>\n\n"
        f"المشترك: {who(t['user_id'], t['name'], t['username'])}\n"
        f"المبلغ: <b>{t['amount']} ج</b> • {SHORT[t['method']]}\n"
        f"حوّل من: <code>{escape(t['sender'] or '')}</code>\n"
        f"الوقت: {t['day']} • شحنات قبل كده: {t['approved']}{warn}\n\n"
        "<i>اتأكد إن الفلوس وصلت عندك فعلًا، مش من الصورة بس.</i>",
        keyboard([button(f"✅ وصلت، ضيف {t['amount']} ج", f"a:t:ok:{t['id']}", GREEN)],
                 [button("✏️ مبلغ تاني", f"a:t:other:{t['id']}"), button("❌ رفض", f"a:t:no:{t['id']}", RED)]),
    )


async def send_topup(admin_id: int, t, bot: Bot) -> None:
    text, markup = topup_card(t)
    await bot.send_photo(admin_id, t["photo"], caption=text, reply_markup=markup, parse_mode="HTML")


async def pay_panel(bot: Bot, db: Database) -> View:
    m, accounts, stars = await db.money(), await db.pay_to(), await db.option(STARS, 0)
    try:
        held = str((await bot.get_my_star_balance()).amount)
    except TelegramAPIError as e:
        log.warning("could not read the Stars balance: %s", e)
        held = "مش قادر أقراه دلوقتي"
    off = "⏸ مش متفعلة"
    text = (
        "<b>💳 الدفع والمحفظة</b>\n\n"
        f"📱 المحفظة: {escape(accounts.get('wallet', off))}\n"
        f"🏦 إنستاباي: {escape(accounts.get('instapay', off).replace(' https', chr(10) + 'https'))}\n"
        f"⭐ النجوم: {f'كل 100 ج = {stars} نجمة' if stars else off}\n\n"
        f"تحويلات وافقت عليها: <b>{m['cash']} ج</b>\n"
        f"نجوم اتدفعت: {m['stars']}\n"
        f"نجوم في رصيد البوت: <b>{held}</b>\n"
        f"طلبات CV: <b>{m['cvs']}</b> (آخر 24 ساعة: {m['today']})\n"
        f"لسه بيملوا البيانات: {m['started']}\n"
        f"رصيد لسه عند المشتركين: {m['owed']} ج"
    )
    waiting = [button(f"💰 طلبات الشحن ({m['pending']})", "a:t:next", GREEN)] if m["pending"] else []
    return text, keyboard(
        waiting, [button("📱 رقم المحفظة", "a:pay:wallet"), button("🏦 حساب إنستاباي", "a:pay:instapay")],
        [button("⭐ سعر النجوم", "a:pay:stars")], [button("🔄 تحديث", "a:pay"), button("🔙 الأرقام", "a:stats")])


ASK_SETTING = {
    "wallet": "📱 ابعت رقم المحفظة اللي المشتركين هيحوّلوا عليه، زي 01012345678",
    "instapay": "🏦 ابعت عنوان إنستاباي بتاعك، زي name@instapay\nأو ابعت رسالة المشاركة من تطبيق إنستاباي زي ما هي، عشان المشترك يلاقي زرار يفتح التطبيق.",
    "stars": "⭐ الـ 100 جنيه رصيد بكام نجمة؟ ابعت رقم، زي 100",
}


async def credit_stars(user_id: int, amount: int, stars: int, charge: str, bot: Bot, db: Database, settings: Settings) -> None:
    """Count a payment once, whether Telegram's message or the regular check brings it first."""
    entry = await db.add_stars(user_id, amount, stars, charge)
    if entry is None:
        return
    try:
        await after_charge(user_id, amount, bot, db)
    except TelegramAPIError as e:
        log.warning("could not tell user %s of a payment: %s", user_id, e)
    for admin_id in settings.admin_ids:
        try:
            await bot.send_message(
                admin_id, f"⭐ <b>شحن بالنجوم</b>\n\n{who(user_id, None, None)} دفع {stars} نجمة، واتضاف له {amount} ج.",
                parse_mode="HTML", reply_markup=keyboard([button("↩️ رجّع النجوم", f"a:t:back:{entry}")]))
        except TelegramAPIError as e:
            log.warning("could not message admin %s: %s", admin_id, e)


def read_payload(payload: str | None) -> tuple[int, int] | None:
    found = re.fullmatch(r"stars:(\d{1,18}):(\d{1,6})", payload or "")
    return (int(found[1]), int(found[2])) if found else None


async def check_stars(bot: Bot, db: Database, settings: Settings) -> None:
    """Read Telegram's own list of payments, in case the bot was cut off just as one arrived."""
    seen = await db.option("stars_seen", 0)
    if not await db.option(STARS, 0) and not seen:
        return
    new = (await bot.get_star_transactions(offset=seen, limit=100)).transactions
    for t in new:
        if isinstance(t.source, TransactionPartnerUser) and (paid := read_payload(t.source.invoice_payload)):
            await credit_stars(*paid, t.amount, t.id, bot, db, settings)
    if new:
        await db.set_option("stars_seen", seen + len(new))


def build_wallet_router() -> Router:
    router = Router()
    router.message.filter(F.chat.type == "private")
    build_admin_part(router)

    @router.pre_checkout_query()
    async def before_payment(query: PreCheckoutQuery, db: Database):
        """Telegram asks before it takes the Stars: is this invoice still right?"""
        paid, stars = read_payload(query.invoice_payload), await db.option(STARS, 0)
        right = paid and stars and paid[0] == query.from_user.id and paid[1] in AMOUNTS \
            and query.currency == "XTR" and query.total_amount == stars_for(paid[1], stars)
        await query.answer(ok=bool(right), error_message=None if right else "السعر اتغير. افتح محفظتك واطلب الشحن من جديد.")

    @router.message(F.successful_payment)
    async def paid(message: Message, bot: Bot, db: Database, settings: Settings):
        p = message.successful_payment
        if who_and_amount := read_payload(p.invoice_payload):
            await credit_stars(*who_and_amount, p.total_amount, p.telegram_payment_charge_id, bot, db, settings)

    @router.message(Command("wallet", "profile"))
    async def wallet(message: Message, db: Database):
        await db.user(message.from_user.id)
        text, markup = await wallet_screen(message.from_user.id, db)
        await message.answer(text, reply_markup=markup, parse_mode="HTML")

    @router.message(Command("terms"))
    async def terms(message: Message):
        await message.answer(TERMS, parse_mode="HTML", reply_markup=keyboard([button("💎 محفظتي", "pay"), HOME]))

    @router.message(Command("paysupport"))
    async def support(message: Message, db: Database):
        await db.user(message.from_user.id)
        await db.wait_for(message.from_user.id, "pay:help")
        await message.answer(SUPPORT, reply_markup=CANCEL)

    @router.message(Waiting("pay"))
    async def typed(message: Message, bot: Bot, db: Database, settings: Settings, waiting: str):
        uid = message.from_user.id
        _, what, raw_id = [*waiting.split(":"), ""][:3]
        text = " ".join((message.text or "").split())
        if what == "help":
            if not text and not message.photo:
                await message.answer(SUPPORT, reply_markup=CANCEL)
                return
            for admin_id in settings.admin_ids:
                try:
                    await bot.send_message(admin_id, f"🙋 <b>مشكلة في الدفع</b> من {who(uid, message.from_user.full_name, message.from_user.username)}\n"
                                           f"رصيده: {await db.balance(uid)} ج", parse_mode="HTML")
                    await bot.copy_message(admin_id, message.chat.id, message.message_id)
                except TelegramAPIError as e:
                    log.warning("could not message admin %s: %s", admin_id, e)
            await db.wait_for(uid, None)
            await message.answer("✅ رسالتك وصلت للإدارة، وهيردوا عليك.", reply_markup=keyboard([button("💎 محفظتي", "pay"), HOME]))
        elif what == "sender":
            if not 5 <= len(text) <= 60:
                await message.answer("اكتب الرقم أو الاسم اللي حوّلت منه، زي 01012345678", reply_markup=CANCEL)
            elif await db.topup_sender(int(raw_id), text):
                await db.wait_for(uid, f"pay:photo:{raw_id}")
                await message.answer("📸 تمام. ابعت صورة شاشة التحويل دلوقتي.", reply_markup=CANCEL)
        elif what == "photo":
            if not message.photo:
                await message.answer("📸 محتاج صورة شاشة التحويل. ابعتها كصورة، مش كملف.", reply_markup=CANCEL)
                return
            best = message.photo[-1]
            await db.wait_for(uid, None)
            if not await db.topup_photo(int(raw_id), best.file_id, best.file_unique_id):
                return
            await message.answer(
                "✅ <b>طلبك وصل</b>\n\nهنراجع التحويل ونضيف الرصيد، وهتوصلك رسالة هنا أول ما يتم.", parse_mode="HTML",
                reply_markup=keyboard([button("💎 محفظتي", "pay"), HOME]))
            t = await db.topup(int(raw_id))
            for admin_id in settings.admin_ids:
                try:
                    await send_topup(admin_id, t, bot)
                except TelegramAPIError as e:
                    log.warning("could not show admin %s a transfer: %s", admin_id, e)

    @router.callback_query(F.data.regexp(r"^pay(:|$)"))
    async def press(query: CallbackQuery, bot: Bot, db: Database):
        uid = query.from_user.id
        await db.user(uid)
        await db.wait_for(uid, None)
        _, action, arg, amount = [*query.data.split(":"), "", "", ""][:4]
        accounts = await db.pay_to()
        amount = int(amount) if amount.isdecimal() and int(amount) in AMOUNTS else None
        if action == "log":
            view = await log_screen(uid, int(arg) if arg.isdecimal() else 0, db)
        elif action == "a" and arg == "stars" and amount and (per := await db.option(STARS, 0)):
            await ack(query)
            await bot.send_invoice(
                uid, title=f"شحن {amount} ج", description="رصيد في محفظتك جوه البوت، بيتضاف فورًا.",
                payload=f"stars:{uid}:{amount}", currency="XTR", provider_token="",
                prices=[LabeledPrice(label=f"رصيد {amount} ج", amount=stars_for(amount, per))])
            return
        elif action == "a" and arg in accounts and amount:
            view = transfer_screen(arg, amount, accounts[arg])
        elif action == "m" and (arg in accounts or arg == "stars" and await db.option(STARS, 0)):
            view = await amounts_screen(arg, db)
        elif action == "sent" and arg in accounts and amount:
            opened = await db.open_topup(uid, arg, amount)
            if opened is None:
                await ack(query, "عندك طلب شحن لسه بيتراجع. أول ما يخلص تقدر تعمل غيره.", alert=True)
                return
            await db.wait_for(uid, f"pay:sender:{opened}")
            view = ("✍️ اكتب الرقم اللي حوّلت منه، زي 01012345678" if arg == "wallet"
                    else "✍️ اكتب اسمك أو عنوان إنستاباي اللي حوّلت منه"), CANCEL
        elif action in ("top", "a", "m", "sent"):
            view = await methods_screen(db)
        else:
            view = await wallet_screen(uid, db)
        await ack(query)
        await show(query, bot, *view)

    return router


def build_admin_part(parent: Router) -> None:
    admin = Router()
    admin.message.filter(IsAdmin())
    admin.callback_query.filter(IsAdmin())
    parent.include_router(admin)

    async def decide(admin_id: int, topup_id: int, amount: int, bot: Bot, db: Database) -> str:
        row = await db.decide_topup(topup_id, admin_id, amount)
        if row is None:
            return "الطلب ده اتراجع خلاص."
        try:
            if amount:
                await after_charge(row["user_id"], amount, bot, db)
            else:
                await bot.send_message(
                    row["user_id"], f"❌ مقدرناش نتأكد من تحويل الـ {row['amount']} ج، فالرصيد متضافش.\n\nلو حوّلت فعلًا، ابعتلنا من /paysupport")
        except TelegramAPIError as e:
            log.warning("could not tell user %s of a decision: %s", row["user_id"], e)
        return f"✅ اتضاف {amount} ج." if amount else "❌ اترفض."

    @admin.message(Waiting("adm"))
    async def typed(message: Message, bot: Bot, db: Database, waiting: str):
        uid, text = message.from_user.id, " ".join((message.text or "").split())
        _, what, topup_id = [*waiting.split(":"), ""][:3]
        if what == "amount":
            if not re.fullmatch(r"[1-9]\d{0,4}", text):
                await message.answer("ابعت المبلغ اللي وصلك رقم بس، زي 150")
                return
            await db.wait_for(uid, None)
            await message.answer(await decide(uid, int(topup_id), int(text), bot, db),
                                 reply_markup=keyboard([button("💳 الدفع", "a:pay")]))
            return
        value = (text if re.fullmatch(r"[1-9]\d{0,4}", text) else None) if what == "stars" else read_account(what, text)
        if value is None:
            await message.answer(ASK_SETTING[what], reply_markup=keyboard([button("❌ إلغاء", "a:pay")]))
            return
        await (db.set_option(STARS, int(value)) if what == "stars" else db.set_pay_to(what, value))
        await db.wait_for(uid, None)
        view = await pay_panel(bot, db)
        await message.answer("✅ اتحفظ.\n\n" + view[0], reply_markup=view[1], parse_mode="HTML")

    @admin.callback_query(F.data.regexp(r"^a:pay(:(wallet|instapay|stars)(:off)?)?$"))
    async def panel(query: CallbackQuery, bot: Bot, db: Database):
        uid = query.from_user.id
        await db.user(uid)
        _, _, what, off = [*query.data.split(":"), "", ""][:4]
        await ack(query)
        if off:
            await (db.set_option(STARS, 0) if what == "stars" else db.set_pay_to(what, None))
        await db.wait_for(uid, f"adm:{what}" if what and not off else None)
        if what and not off:
            await show(query, bot, ASK_SETTING[what], keyboard([button("⏸ وقّف الطريقة دي", f"a:pay:{what}:off", RED)],
                                                               [button("❌ إلغاء", "a:pay")]))
        else:
            await show(query, bot, *await pay_panel(bot, db))

    @admin.callback_query(F.data.regexp(r"^a:t:(next|(ok|no|other|back|back!):\d{1,18})$"))
    async def topup_action(query: CallbackQuery, bot: Bot, db: Database):
        uid = query.from_user.id
        _, _, action, raw_id = [*query.data.split(":"), ""][:4]
        if action == "next":
            await ack(query)
            t = await db.next_topup()
            await (send_topup(uid, t, bot) if t else show(query, bot, *await pay_panel(bot, db)))
            return
        if action in ("back", "back!"):
            if action == "back":
                await ack(query)
                await bot.send_message(uid, "متأكد؟ النجوم هترجع للمشترك، والرصيد هيتخصم منه.",
                                       reply_markup=keyboard([button("↩️ أيوه، رجّعها", f"a:t:back!:{raw_id}", RED)]))
                return
            row = await db.take_back_stars(int(raw_id))
            if row is None:
                await ack(query, "مينفعش: الرصيد اتصرف أو النجوم رجعت قبل كده.", alert=True)
                return
            try:
                await bot.refund_star_payment(row["user_id"], row["charge"])
            except TelegramAPIError as e:
                log.warning("Stars were not returned: %s", e)
                await db.undo_refund(int(raw_id))
                await ack(query, "تليجرام مقبلش الاسترجاع. الرصيد زي ما هو.", alert=True)
                return
            await ack(query)
            await show(query, bot, "↩️ النجوم رجعت للمشترك.")
            return
        t = await db.topup(int(raw_id))
        if t is None or t["status"] != "pending":
            await ack(query, "الطلب ده اتراجع خلاص.", alert=True)
            result = "✅ اتوافق عليه." if t and t["status"] == "approved" else "❌ اترفض."
        elif action == "other":
            await db.user(uid)
            await db.wait_for(uid, f"adm:amount:{raw_id}")
            await ack(query)
            await bot.send_message(uid, f"✏️ وصلك كام فعلًا في طلب #{raw_id}؟ ابعت الرقم.")
            return
        else:
            result = await decide(uid, int(raw_id), t["amount"] if action == "ok" else 0, bot, db)
            await ack(query, result)
        if isinstance(query.message, Message) and query.message.photo:
            try:
                await query.message.edit_caption(caption=f"{topup_card(t)[0]}\n\n<b>{result}</b>", parse_mode="HTML")
            except TelegramAPIError as e:
                log.info("card not changed: %s", e)
