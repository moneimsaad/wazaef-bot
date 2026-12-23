import logging

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

log = logging.getLogger(__name__)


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
