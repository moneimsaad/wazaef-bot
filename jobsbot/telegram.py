import logging

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramUnauthorizedError
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from .config import Settings

log = logging.getLogger(__name__)


async def bot_name(bot: Bot) -> str | None:
    """The bot's username, for share links. None when it cannot be read: a job must still go out."""
    try:
        return (await bot.me()).username  # aiogram asks Telegram once and remembers
    except TelegramUnauthorizedError:
        raise
    except Exception as e:
        log.warning("could not read the bot's own name: %s", type(e).__name__)
        return None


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


async def tell_admins(bot: Bot, settings: Settings, text: str) -> None:
    for admin_id in settings.admin_ids:
        try:
            await bot.send_message(admin_id, text)
        except Exception as e:
            log.warning("could not message admin %s: %s", admin_id, e)
