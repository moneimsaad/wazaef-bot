"""Connects commands, typed text and buttons to the screens."""
import logging
import re

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    ForceReply,
    InlineQuery,
    InlineQueryResultArticle,
    InputTextMessageContent,
    LinkPreviewOptions,
    Message,
    ReplyKeyboardRemove,
)

from . import cv
from . import screens as ui
from . import setup
from .apply import build_apply_router, front, open_trial
from .admin import build_admin_home, build_admin_router
from .config import Settings
from .cvmake import build_cv_router, intro
from .db import Database
from .invite import CannotCheck, channel_of, check
from .places import PLACES
from .render import REPORT_REASONS, job_buttons, job_message, report_buttons
from .taxonomy import Taxonomy, parent
from .telegram import ack, bot_name, set_buttons, show, tell_admins, with_search
from .wallet import build_wallet_router

log = logging.getLogger(__name__)
COMMANDS = [
    BotCommand(command="start", description="الرئيسية"),
    BotCommand(command="latest", description="أحدث الوظايف"),
    BotCommand(command="today", description="ملخص وظايف اليوم"),
    BotCommand(command="mine", description="تخصصاتي"),
    BotCommand(command="topics", description="إضافة تخصص"),
    BotCommand(command="saved", description="الوظايف المحفوظة"),
    BotCommand(command="applied", description="الوظايف اللي قدّمت عليها"),
    BotCommand(command="places", description="المحافظات"),
    BotCommand(command="experience", description="سنين الخبرة"),
    BotCommand(command="work", description="نوع الشغل"),
    BotCommand(command="cv", description="اطلب CV احترافي"),
    BotCommand(command="orders", description="طلباتي، واستلام الـ CV تاني"),
    BotCommand(command="wallet", description="محفظتي وشحن الرصيد"),
    BotCommand(command="setup", description="ضبط الحساب خطوة بخطوة"),
    BotCommand(command="settings", description="الإعدادات"),
    BotCommand(command="stop", description="إيقاف الوظايف"),
    BotCommand(command="help", description="المساعدة"),
]


async def reply(message: Message, view: ui.View) -> None:
    await message.answer(view[0], reply_markup=await with_search(message.bot, view[1]), parse_mode="HTML")


async def send_latest(user_id: int, db: Database, settings: Settings) -> tuple[str, bool]:
    """Queue the newest jobs. Returns (what to tell the user, whether anything was queued)."""
    if (await db.user(user_id))["state"] != "active":
        return "الوظايف متوقفة عندك. شغّلها من ⚙️ الإعدادات.", False
    if not await db.topics(user_id):
        return "اختار تخصصك الأول من «📝 إضافة تخصص».", False
    count = await db.queue_latest(user_id, settings.job_ttl_days)
    if not count:
        return "مفيش وظايف جديدة في تخصصاتك دلوقتي. أول ما تنزل هتوصلك 🔔", False
    return f"📬 هتوصلك {ui.jobs_count(count)} حالًا", True


async def remove_old_keyboard(handler, event: Message | CallbackQuery, data: dict):
    """Older versions left a keyboard at the bottom of the chat. Telegram removes it only with a message."""
    message = event if isinstance(event, Message) else event.message
    if message and message.chat.type == "private" and await data["db"].take_old_keyboard(event.from_user.id):
        try:
            await data["bot"].send_message(
                event.from_user.id, "✨ رتبنا البوت: كل الزراير بقت هنا في الشات.", reply_markup=ReplyKeyboardRemove()
            )
        except Exception as e:  # Never in the way of what the user asked for.
            log.warning("could not remove the old keyboard: %s", e)
    return await handler(event, data)


async def send_job(bot: Bot, user_id: int, job, taxonomy: Taxonomy, saved: bool = False, applied: bool = False,
                   note: str = "", helper: bool = False) -> None:
    await bot.send_message(
        user_id, job_message(job, taxonomy) + note, parse_mode="HTML",
        reply_markup=job_buttons(job, await bot_name(bot), saved, applied, helper),
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )


async def remember_name(handler, event: Message | CallbackQuery, data: dict):
    """Keep the name the admin sees up to date. After the handler: /start is what stores a new user."""
    result = await handler(event, data)
    if event.from_user and not event.from_user.is_bot:
        try:
            await data["db"].set_name(event.from_user.id, event.from_user.full_name, event.from_user.username)
        except Exception:
            log.exception("could not store a name")
    return result


async def forget_question(handler, message: Message, data: dict):
    """A command means the user moved on, so what they type next is no answer."""
    if message.from_user and (message.text or "").startswith("/"):
        await data["db"].wait_for(message.from_user.id, None)
    return await handler(message, data)


async def cv_view(user_id: int, bot: Bot, db: Database) -> ui.View:
    if await db.can_apply(user_id):
        return await front(user_id, db)
    asked = (await db.user(user_id))["cv_notify_at"] is not None
    return cv.screen(asked, (await db.cv_asked())[0], await bot_name(bot))


def build_router() -> Router:
    router = Router()
    router.message.outer_middleware(remember_name)
    router.callback_query.outer_middleware(remember_name)
    router.message.outer_middleware(forget_question)
    router.include_router(build_admin_router())
    router.include_router(build_wallet_router())
    router.include_router(build_cv_router())
    router.include_router(build_apply_router())
    router.include_router(build_admin_home())  # after the ones that wait for an answer
    user = Router()
    user.message.filter(F.chat.type == "private")
    user.message.outer_middleware(remove_old_keyboard)
    user.callback_query.outer_middleware(remove_old_keyboard)

    # ---- commands (and the same words, still sent by the bottom keyboard of older versions) ----

    @user.message(CommandStart())
    async def start(message: Message, command: CommandObject, bot: Bot, db: Database, settings: Settings,
                    taxonomy: Taxonomy):
        uid, payload = message.from_user.id, (command.args or "").strip()
        if trial := re.fullmatch(r"try_(\d{9})", payload, re.ASCII):
            await open_trial(message, bot, db, settings, int(trial[1]))
            return
        shared = re.fullmatch(r"job_(\d{1,18})", payload)
        about_cv = re.fullmatch(r"cv(?:[-_](\w{1,28}))?", payload, re.ASCII)  # the ad of the CV feature; cv-01: from group 01
        order_cv = re.fullmatch(r"order(?:[-_](\w{1,28}))?", payload, re.ASCII)  # the ad of the CV service
        if ad := about_cv or order_cv:
            payload = ad[1] or payload
        source = "share" if shared else payload.lower() if re.fullmatch(r"[\w-]{1,32}", payload, re.ASCII) else None
        if source and not shared:
            source = await db.link_code(source)
        await db.register(uid, source)
        if source and uid not in db.admins:
            await db.count_start(source)
        if shared:
            # Opening a friend's link must not restart jobs the user paused.
            if (await db.user(uid))["state"] == "blocked":
                await db.activate(uid)
            if job := await db.public_job(int(shared[1]), uid):
                old = job["days"] >= settings.job_ttl_days
                note = "\n\n⏳ <i>الإعلان قديم، اتأكد إنها لسه متاحة.</i>" if old else ""
                await send_job(bot, uid, job, taxonomy, note=note, helper=await db.can_apply(uid))
                await db.mark_opened(uid, job["job_id"])
            else:
                await message.answer("الوظيفة دي مش متاحة دلوقتي.")
            if not await db.topics(uid):
                await reply(message, await ui.home(uid, message.from_user.first_name, db, taxonomy))
            return
        await db.activate(uid)
        if about_cv:
            text, markup = await cv_view(uid, bot, db)
            if await db.can_apply(uid):
                await reply(message, (text, markup))
                return
            await cv.send_poster(bot, uid, text, markup)
            return
        if order_cv:
            await reply(message, intro(await db.cv(uid), await db.cv_orders(uid, 3)))
            return
        await reply(message, await ui.home(uid, message.from_user.first_name, db, taxonomy))

    @user.message(Command("latest"))
    @user.message(F.text == ui.LATEST)
    async def latest(message: Message, db: Database, settings: Settings):
        text, _ = await send_latest(message.from_user.id, db, settings)
        await message.answer(text, reply_markup=ui.keyboard([ui.button("🏠 الرئيسية", "home")]))

    @user.message(Command("today"))
    async def today(message: Message, db: Database, taxonomy: Taxonomy):
        await reply(message, await ui.today_screen(message.from_user.id, "", db, taxonomy))

    @user.message(F.document)
    async def sent_cv(message: Message, bot: Bot, db: Database):
        """Most likely a CV: say that the feature is still to come. The file is not kept."""
        await reply(message, await cv_view(message.from_user.id, bot, db))

    @user.message(Command("mine"))
    @user.message(F.text == ui.MINE)
    async def mine(message: Message, db: Database, taxonomy: Taxonomy):
        await reply(message, await ui.mine_screen(message.from_user.id, 0, db, taxonomy))

    @user.message(Command("topics"))
    @user.message(F.text.in_({ui.ADD, "➕ إضافة تخصص"}))
    async def add(message: Message, db: Database, taxonomy: Taxonomy):
        await reply(message, await ui.sectors_screen(message.from_user.id, db, taxonomy))

    @user.message(Command("saved"))
    @user.message(F.text == ui.SAVED)
    async def saved(message: Message, db: Database):
        await reply(message, await ui.saved_screen(message.from_user.id, 0, db))

    @user.message(Command("applied"))
    async def applied(message: Message, db: Database):
        await reply(message, await ui.applied_screen(message.from_user.id, 0, db))

    @user.message(Command("places"))
    @user.message(F.text == ui.PLACE)
    async def places(message: Message, db: Database):
        await reply(message, await ui.places_screen(message.from_user.id, db))

    @user.message(Command("setup"))
    async def guided_setup(message: Message, db: Database, settings: Settings, taxonomy: Taxonomy):
        view, _ = await setup.press(message.from_user.id, message.from_user.first_name, "", db, settings, taxonomy)
        await reply(message, view)

    @user.message(Command("experience"))
    async def experience(message: Message, db: Database):
        await reply(message, await ui.experience_screen(message.from_user.id, db))

    @user.message(Command("work"))
    async def work(message: Message, db: Database):
        await reply(message, await ui.work_screen(message.from_user.id, db))

    @user.message(Command("settings"))
    @user.message(F.text == ui.SETTINGS)
    async def settings_menu(message: Message, db: Database, settings: Settings):
        uid = message.from_user.id
        await reply(message, await ui.settings_screen(uid, db))

    @user.message(Command("channel"))
    async def channel(message: Message, settings: Settings):
        links = "\n".join(f"https://t.me/{c}" for c in settings.web_channels)
        await message.answer(f"القناة فيها كل الوظايف أول بأول 👇\n{links}" if links else "مفيش قناة عامة متاحة دلوقتي.")

    @user.message(Command("stop"))
    async def stop(message: Message, db: Database):
        await db.user(message.from_user.id)
        await db.deactivate(message.from_user.id)
        await message.answer(
            "⏸ <b>الوظايف متوقفة</b>\nاختياراتك محفوظة، وتقدر ترجع في أي وقت.",
            reply_markup=ui.keyboard([ui.button("▶️ شغّل الوظايف", "resume", ui.GREEN)]),
            parse_mode="HTML",
        )

    @user.message(Command("delete_me"))
    async def delete_me(message: Message):
        await reply(message, ui.delete_screen())

    @user.message(Command("id"))
    async def show_id(message: Message):
        await message.answer(f"<code>{message.from_user.id}</code>", parse_mode="HTML")

    @user.message(F.text, ~F.text.startswith("/"))
    async def search(message: Message, db: Database, taxonomy: Taxonomy):
        uid = message.from_user.id
        if key := taxonomy.by_path(message.text):  # picked from the live results
            if parent(key) and not ui.chosen(key, await db.topics(uid)):
                await db.change_topics(uid, lambda old: old if ui.chosen(key, old) else taxonomy.toggle(old, key))
            view = await ui.node_screen(uid, key if taxonomy.by_key[key].children else parent(key), db, taxonomy)
        else:
            view = await ui.search_screen(uid, message.text, db, taxonomy)
        state = (await db.user(uid))["setup"]
        if setup.in_step(state, "sec"):
            view = setup.wrap(view, state, bool(await db.topics(uid)))
        await reply(message, view)

    @user.message()
    async def anything_else(message: Message):
        await reply(message, ui.help_screen())

    @user.inline_query()
    async def live_search(query: InlineQuery, db: Database, taxonomy: Taxonomy):
        # Only in the bot's own chat: anywhere else a pick would just post a word.
        found = []
        if query.chat_type == "sender":
            found = ui.live_results(query.query, await db.topics(query.from_user.id), taxonomy)
        try:
            await query.answer([
                InlineQueryResultArticle(
                    id=key, title=title, description=line, input_message_content=InputTextMessageContent(message_text=text)
                ) for key, title, line, text in found
            ], cache_time=5, is_personal=True)
        except TelegramBadRequest as e:
            log.info("late search answer: %s", e)  # the user has typed on

    # ---- buttons ----

    @user.callback_query(F.data == "find")
    async def ask_for_the_job(query: CallbackQuery, bot: Bot, db: Database):
        await ack(query)
        await db.wait_for(query.from_user.id, None)
        await bot.send_message(
            query.from_user.id, "🔍 اكتب شغلك أو تخصصك:",
            reply_markup=ForceReply(input_field_placeholder="مثلًا: محاسب تكاليف"),
        )

    @user.callback_query(F.data == "delete")
    async def delete(query: CallbackQuery, bot: Bot, db: Database):
        await db.delete_user(query.from_user.id)
        await ack(query, "اتمسحت")
        await show(query, bot, "🗑 بياناتك اتمسحت.")
        await bot.send_message(
            query.from_user.id, "لو حبيت ترجع، ابعت /start", reply_markup=ReplyKeyboardRemove()
        )

    @user.callback_query(F.data == "joined")
    async def joined(query: CallbackQuery, bot: Bot, db: Database, settings: Settings):
        """Pressed on the card that invites to the channel."""
        channel = channel_of(settings)
        try:
            inside = channel and await check(bot, db, channel, query.from_user.id)
        except (CannotCheck, TelegramAPIError) as e:
            log.warning("could not check a membership: %s", e)
            await ack(query, "مش قادر أتأكد دلوقتي. جرّب بعد شوية.", alert=True)
            return
        if not inside:
            await ack(query, "لسه مش لاقيك في القناة. دوس «اشترك في القناة» الأول، وبعدين ارجع هنا.", alert=True)
            return
        await ack(query, "نورت القناة 🎉")
        await db.set_invite_message(query.from_user.id, None)  # the card becomes the thanks, and stays
        await show(query, bot, "🎉 <b>نورت القناة!</b>\n\nوظايف تخصصك هتفضل توصلك هنا في البوت.",
                   ui.keyboard([ui.button("🏠 الرئيسية", "home")]))

    @user.callback_query(F.data == "latest")
    async def latest_button(query: CallbackQuery, db: Database, settings: Settings):
        text, queued = await send_latest(query.from_user.id, db, settings)
        await ack(query, text, alert=not queued)

    @user.callback_query(F.data.in_({"cv:yes", "cv:yes:card"}))
    async def cv_notify(query: CallbackQuery, bot: Bot, db: Database):
        uid = query.from_user.id
        await db.user(uid)
        await db.ask_for_cv(uid)
        await ack(query, "🔥 مكانك محجوز! هنبعتلك هنا أول ما نشتغل.", alert=True)
        await set_buttons(query, cv.buttons(True, await bot_name(bot), home=query.data == "cv:yes"))

    @user.callback_query(F.data.regexp(r"^dayall:f\d{1,3}$"))
    async def all_jobs_of_today(query: CallbackQuery, db: Database):
        uid = query.from_user.id
        if (await db.user(uid))["state"] != "active":
            await ack(query, "الوظايف متوقفة عندك. شغّلها من ⚙️ الإعدادات.", alert=True)
            return
        count = await db.queue_today(uid, query.data.split(":")[1])
        await ack(query, f"📬 هتوصلك {ui.jobs_count(count)} ورا بعض، كل واحدة بتفاصيلها." if count
                  else "الوظايف في الطريق ليك 📬")

    @user.callback_query(F.data.regexp(r"^day:\d{1,18}$"))
    async def job_of_today(query: CallbackQuery, bot: Bot, db: Database, taxonomy: Taxonomy):
        """Opened from the summary: a new message, so the summary stays."""
        uid, job_id = query.from_user.id, int(query.data[4:])
        await db.user(uid)
        job = await db.public_job(job_id, uid)
        if job is None:
            await ack(query, "الوظيفة دي مش متاحة دلوقتي.", alert=True)
            return
        await ack(query)
        done = await db.received_job(uid, job_id) or {"saved": False, "applied": False}
        await send_job(bot, uid, job, taxonomy, done["saved"], done["applied"], helper=await db.can_apply(uid))
        await db.mark_opened(uid, job_id)

    @user.callback_query(F.data == "new:mine")
    async def from_job(query: CallbackQuery, bot: Bot, db: Database, taxonomy: Taxonomy):
        """Pressed under a job: open a new message, so the job stays in the chat."""
        await ack(query)
        text, markup = await ui.mine_screen(query.from_user.id, 0, db, taxonomy)
        await bot.send_message(query.from_user.id, text, reply_markup=markup, parse_mode="HTML")

    @user.callback_query(F.data.regexp(r"^job:[a-z]+:\d{1,18}$"))
    async def job_action(query: CallbackQuery, bot: Bot, db: Database, settings: Settings, taxonomy: Taxonomy):
        """Buttons under a job. Only the buttons change, so the ad itself stays readable."""
        uid = query.from_user.id
        _, action, raw_id = query.data.split(":")
        job_id = int(raw_id)
        job = await db.received_job(uid, job_id)
        if job is None or action == "open" and job["status"] != "published" and not job["applied"]:
            await ack(query, "الوظيفة دي مش متاحة دلوقتي.", alert=True)
            return
        username, helper = await bot_name(bot), await db.can_apply(uid)
        if action == "open":
            await ack(query)
            stopped = "" if job["status"] == "published" else "\n\n⛔ <i>الإعلان ده اتوقف من عندنا، خد بالك.</i>"
            await send_job(bot, uid, job, taxonomy, job["saved"], job["applied"], stopped, helper and not stopped)
        elif action == "save":
            await db.toggle_saved(uid, job_id)
            saved = not job["saved"]
            await ack(query, "⭐ اتحفظت. هتلاقيها في «المحفوظة»" if saved else "اتشالت من المحفوظة")
            await set_buttons(query, job_buttons(job, username, saved, job["applied"], helper))
        elif action == "apply":
            await db.toggle_applied(uid, job_id)
            on = not job["applied"]
            await ack(query, "📮 اتسجلت في «تقديماتي». بالتوفيق!" if on else "اتشالت من «تقديماتي»")
            await set_buttons(query, job_buttons(job, username, job["saved"], on, helper))
        elif action == "report":
            await ack(query)
            await set_buttons(query, report_buttons(job_id))
        elif action in REPORT_REASONS:
            held = await db.report(uid, job_id, action, settings.report_limit)
            if action == "topic":
                note = "شكرًا، ده بيساعدنا نحسّن التصنيف. لو بيتكرر راجع «تخصصاتي»."
            else:
                note = "شكرًا، بلاغك وصل. لو كتر الإبلاغ عن الإعلان هنوقفه ونراجعه."
            await ack(query, note, alert=True)
            await set_buttons(query, job_buttons(job, username, job["saved"], job["applied"], helper))
            if held:
                await tell_admins(bot, settings, "🚩 إعلان اتوقف بسبب بلاغات المشتركين، ومحتاج قرارك: /review",
                                  ui.keyboard([ui.button("🔎 راجعه", "a:review", ui.GREEN)]))
        else:
            await ack(query)
            await set_buttons(query, job_buttons(job, username, job["saved"], job["applied"], helper))

    @user.callback_query()
    async def menu(query: CallbackQuery, bot: Bot, db: Database, settings: Settings, taxonomy: Taxonomy):
        uid = query.from_user.id
        action, _, arg = (query.data or "").partition(":")
        step = (await db.user(uid))["setup"]
        await db.wait_for(uid, None)  # they left the question on the screen
        note = None

        if action == "s" and arg not in taxonomy.sectors:  # a menu from before the buttons were split
            action = "sec"
        if action == "setup":
            view, note = await setup.press(uid, query.from_user.first_name, arg, db, settings, taxonomy)
        elif action == "sec":
            view = await ui.sectors_screen(uid, db, taxonomy)
        elif action == "s" and arg in taxonomy.sectors:
            view = await ui.sector_screen(uid, arg, db, taxonomy)
        elif action in ("d", "w") and arg in taxonomy.by_key or action == "t" and parent(arg) in taxonomy.by_key:
            if action != "d" and arg in taxonomy.by_key:
                await db.change_topics(uid, lambda old: taxonomy.toggle(old, arg))
                on = ui.chosen(arg, await db.topics(uid))
                note = f"{'✅ اتضاف' if on else '❌ اتشال'}: {taxonomy.by_key[arg].name}"
            view = await ui.node_screen(uid, parent(arg) if action == "t" else arg, db, taxonomy)
        elif action == "done" and await db.topics(uid):
            view = await ui.done_screen(uid, db, settings, taxonomy)
        elif action in ("mine", "done"):
            view = await ui.mine_screen(uid, int(arg) if arg.isdecimal() else 0, db, taxonomy)
        elif action == "x":
            key, _, page = arg.partition(":")
            await db.change_topics(uid, lambda old: old - {key})
            note = f"❌ اتشال: {taxonomy.label(key)}"
            view = await ui.mine_screen(uid, int(page) if page.isdecimal() else 0, db, taxonomy)
        elif action == "clear" and (topics := await db.topics(uid)):
            view = ui.clear_screen(len(topics))
        elif action in ("clear", "cleared"):
            await db.change_topics(uid, lambda old: set())
            view = await ui.mine_screen(uid, 0, db, taxonomy)
        elif action == "saved":
            view = await ui.saved_screen(uid, int(arg) if arg.isdecimal() else 0, db)
        elif action == "applied":
            view = await ui.applied_screen(uid, int(arg) if arg.isdecimal() else 0, db)
        elif action == "today":
            view = await ui.today_screen(uid, arg, db, taxonomy)
        elif action == "cv":
            view = await cv_view(uid, bot, db)
        elif action == "pl":
            if arg == "all" or arg in PLACES.names:
                await db.set_places(uid, None if arg == "all" else arg)
            view = await ui.places_screen(uid, db)
        elif action == "work":
            if arg in ("strict", *ui.WORK_TYPES):
                await db.toggle_work(uid, arg)
            view = await ui.work_screen(uid, db)
        elif action == "exp":
            if arg == "any" or arg in map(str, ui.EXPERIENCE):
                await db.set_experience(uid, None if arg == "any" else int(arg))
            view = await ui.experience_screen(uid, db)
        elif action in ("set", "gen", "quiet", "stop"):
            if action == "gen":
                await db.toggle_general(uid)
            elif action == "quiet":
                await db.toggle_quiet(uid)
            elif action == "stop":
                await db.deactivate(uid)
                note = "⏸ الوظايف اتوقفت"
            view = await (ui.alerts_screen(uid, db) if setup.in_step(step, action)
                          else ui.settings_screen(uid, db))
        elif action == "del":
            view = ui.delete_screen()
        elif action == "help":
            view = ui.help_screen()
        else:
            if action == "resume":
                await db.activate(uid)
                note = "🟢 الوظايف اشتغلت"
            view = await ui.home(uid, query.from_user.first_name, db, taxonomy)

        if setup.in_step(step, action):
            if action == "exp" and arg:  # one answer is enough: go straight on
                view, note = await setup.move(uid, setup.REVIEW if step > setup.EDITING else step + 1, db, taxonomy)
            else:
                view = setup.wrap(view, step, bool(await db.topics(uid)))
        await ack(query, note)
        await show(query, bot, *view)

    router.include_router(user)
    return router
