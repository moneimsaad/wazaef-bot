import logging

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramUnauthorizedError
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message, User

from .config import Settings

log = logging.getLogger(__name__)


async def profile(bot: Bot) -> User | None:
    """The bot's own account. None when it cannot be read: a job must still go out."""
    try:
        return await bot.me()  # aiogram asks Telegram once and remembers
    except TelegramUnauthorizedError:
        raise
    except Exception as e:
        log.warning("could not read the bot's own name: %s", type(e).__name__)
        return None


async def bot_name(bot: Bot) -> str | None:
    """The bot's username, for share links."""
    me = await profile(bot)
    return me.username if me else None


async def with_search(bot: Bot, markup: InlineKeyboardMarkup | None) -> InlineKeyboardMarkup | None:
    """Make the search buttons live: results while typing. That needs inline mode, which only @BotFather can
    turn on, and Telegram refuses such a button without it. Until then the button asks for a message."""
    if not markup or not any(b.callback_data == "find" for row in markup.inline_keyboard for b in row):
        return markup
    me = await profile(bot)
    if not me or not me.supports_inline_queries:
        return markup
    live = {"callback_data": None, "switch_inline_query_current_chat": ""}
    return InlineKeyboardMarkup(inline_keyboard=[
        [b.model_copy(update=live) if b.callback_data == "find" else b for b in row] for row in markup.inline_keyboard
    ])


async def show(query: CallbackQuery, bot: Bot, text: str, markup: InlineKeyboardMarkup | None = None) -> None:
    """Edit the menu in place, or send a new one when the old message is out of reach."""
    markup = await with_search(bot, markup)
    if isinstance(query.message, Message):
        try:
            await query.message.edit_text(text, reply_markup=markup, parse_mode="HTML")
            return
        except TelegramBadRequest as e:
            if "not modified" in str(e):
                return
    await bot.send_message(query.from_user.id, text, reply_markup=markup, parse_mode="HTML")


async def ack(query: CallbackQuery, text: str | None = None, alert: bool = False) -> None:
    """Stop the button's spinner. A press answered too late must not stop the action itself."""
    try:
        await query.answer(text[:200] if text else None, show_alert=alert)
    except TelegramBadRequest as e:
        log.info("late button press: %s", e)


async def set_buttons(query: CallbackQuery, markup: InlineKeyboardMarkup) -> None:
    if isinstance(query.message, Message):
        try:
            await query.message.edit_reply_markup(reply_markup=markup)
        except TelegramBadRequest as e:
            log.info("buttons not changed: %s", e)


async def tell_admins(bot: Bot, settings: Settings, text: str, markup: InlineKeyboardMarkup | None = None) -> None:
    for admin_id in settings.admin_ids:
        try:
            await bot.send_message(admin_id, text, reply_markup=markup)
        except Exception as e:
            log.warning("could not message admin %s: %s", admin_id, e)
