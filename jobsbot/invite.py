"""Invites the bot's subscribers who are not in the channel, a few times a day.

Membership is asked from Telegram right before every card, so nobody who joined
gets another one. Each card replaces the one before it in the chat.
"""
import asyncio
import logging

from aiogram import Bot
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNotFound,
    TelegramRetryAfter,
    TelegramUnauthorizedError,
)
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions

from .config import Settings
from .db import Database
from .screens import GREEN, button, keyboard

log = logging.getLogger(__name__)
TITLES = ["📢 <b>لسه مش معانا في القناة؟</b>", "🔔 <b>متفوّتش وظايف النهارده</b>", "💼 <b>كل الوظايف في مكان واحد</b>"]
TEXTS = [
    "البوت بيبعتلك وظايف تخصصك بس. في القناة هتلاقي كل الوظايف في كل المجالات أول ما تنزل.",
    "اشترك في القناة، وشوف كل الوظايف الجديدة في كل المجالات والمحافظات أول بأول.",
    "ممكن تلاقي في القناة فرصة ليك أو لحد تعرفه، في أي مجال وأي محافظة.",
]
# Telegram's words for someone it cannot find in the channel.
_STRANGER = ("user not found", "participant_id_invalid", "member not found", "user_not_participant")


class CannotCheck(Exception):
    """Telegram does not tell this bot who is in the channel."""


def channel_of(settings: Settings) -> str | None:
    return settings.web_channels[0] if settings.web_channels else None


def card(channel: str, count: int, jobs_today: int) -> tuple[str, InlineKeyboardMarkup]:
    today = f"\n\n🆕 نزل آخر 24 ساعة: <b>{jobs_today}</b> وظيفة" if jobs_today >= 10 else ""
    text = f"{TITLES[count % 3]}\n\n{TEXTS[count % 3]}{today}\n\nhttps://t.me/{channel}"
    return text, keyboard(
        [InlineKeyboardButton(text="📢 اشترك في القناة", url=f"https://t.me/{channel}", style=GREEN)],
        [button("✅ اشتركت", "joined")],
    )


async def check(bot: Bot, db: Database, channel: str, user_id: int) -> bool:
    """Is the user in the channel? Stores the answer, and the name Telegram gives with it."""
    try:
        member = await bot.get_chat_member(f"@{channel}", user_id)
    except TelegramBadRequest as e:
        if not any(words in str(e).lower() for words in _STRANGER):
            raise CannotCheck(str(e)) from e
        inside = False
    except (TelegramForbiddenError, TelegramNotFound) as e:
        raise CannotCheck(str(e)) from e
    else:
        inside = member.status in ("creator", "administrator", "member") or bool(getattr(member, "is_member", False))
        await db.set_name(user_id, member.user.full_name, member.user.username)
    await db.set_membership(user_id, inside)
    return inside


class Inviter:
    def __init__(self, bot: Bot, db: Database, settings: Settings, limiter, tell_admins, pause: float = 60):
        self.bot, self.db, self.settings, self.limiter = bot, db, settings, limiter
        self.tell_admins, self.pause = tell_admins, pause
        self.told = False

    async def run(self) -> None:
        while True:
            wait = self.pause
            try:
                if await self.step():
                    wait = 1
            except TelegramUnauthorizedError:
                raise
            except TelegramRetryAfter as e:
                self.limiter.pause(e.retry_after + 1)
                wait = e.retry_after + 1
            except CannotCheck as e:
                log.warning("cannot read the members of the channel: %s", e)
                wait = 900
                if not self.told:
                    self.told = True
                    await self.tell_admins(
                        self.bot, self.settings,
                        f"⚠️ مش عارف أشوف مين مشترك في @{channel_of(self.settings)}، فكارت الاشتراك واقف. "
                        "اتأكد إن البوت أدمن في القناة.",
                    )
            except Exception:
                log.exception("inviting to the channel failed, retrying")
            await asyncio.sleep(wait)

    async def step(self) -> int:
        """Look at one batch of users. Returns how many there were."""
        channel = channel_of(self.settings)
        if channel is None:
            return 0
        users = await self.db.to_check()
        jobs_today = await self.db.jobs_today() if users else 0
        for user in users:
            await self.limiter.wait()
            try:
                if await check(self.bot, self.db, channel, user["id"]):
                    await self.remove_card(user)
                elif user["due"]:
                    await self.invite(user, channel, jobs_today)
            except (TelegramForbiddenError, TelegramNotFound):
                await self.db.deactivate(user["id"], "blocked")
            except (TelegramRetryAfter, TelegramUnauthorizedError):
                raise
            except TelegramAPIError as e:  # this user only: the others go on
                log.warning("user %s was not invited: %s", user["id"], e)
                await self.db.touch_check(user["id"])
        return len(users)

    async def invite(self, user, channel: str, jobs_today: int) -> None:
        # Counted before it is sent: after a crash a card may be missed, never repeated.
        await self.db.claim_invite(user["id"])
        await self.remove_card(user)
        text, markup = card(channel, user["invite_count"], jobs_today)
        await self.limiter.wait()
        sent = await self.bot.send_message(
            user["id"], text, reply_markup=markup, parse_mode="HTML",
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
        await self.db.set_invite_message(user["id"], sent.message_id)

    async def remove_card(self, user) -> None:
        if user["invite_message"] is None:
            return
        await self.db.set_invite_message(user["id"], None)
        try:
            await self.bot.delete_message(user["id"], user["invite_message"])
        except TelegramBadRequest:
            pass  # already deleted, or older than Telegram allows
