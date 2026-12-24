"""Puts the channel's own job posts in the current layout, by editing them after they are posted.

Another tool posts them. This runs slowly on purpose: Telegram limits a chat to
about 20 messages a minute, and the tool that posts needs most of that.
"""
import asyncio
import logging

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import LinkPreviewOptions

from .config import Settings
from .db import Database
from .taxonomy import Taxonomy
from .template import layout

log = logging.getLogger(__name__)


class ChannelEditor:
    def __init__(self, bot: Bot, db: Database, settings: Settings, taxonomy: Taxonomy, tell_admins, pause: float = 10):
        self.bot, self.db, self.settings, self.taxonomy = bot, db, settings, taxonomy
        self.tell_admins, self.pause = tell_admins, pause
        self.told = False

    async def run(self) -> None:
        while True:
            wait = self.pause
            try:
                await self.step()
            except TelegramRetryAfter as e:
                wait = e.retry_after + 30  # leave the room to the tool that posts
            except Exception:
                log.exception("editing a channel post failed, retrying")
                wait = 60
            await asyncio.sleep(wait)

    async def step(self) -> bool:
        """Edit one waiting post. False when none waits."""
        job = await self.db.next_restyle()
        if job is None:
            return False
        channel = job["source_url"].split("/")[3]
        text = layout(
            job["body"], job["contacts"], job["topics"], job["places"], self.taxonomy,
            job["posted_at"], job["ad_age"], channel,
        )
        result = "done"
        try:
            await self.bot.edit_message_text(
                text, chat_id=job["source_chat_id"], message_id=job["source_message_id"], parse_mode="HTML",
                link_preview_options=LinkPreviewOptions(is_disabled=True),
            )
        except (TelegramBadRequest, TelegramForbiddenError) as e:
            if "not modified" not in str(e):
                result = "failed"
                log.warning("channel post %s was not edited: %s", job["source_url"], e)
                refused = isinstance(e, TelegramForbiddenError) or "can't be edited" in str(e) or "rights" in str(e)
                if refused and not self.told:
                    self.told = True
                    await self.tell_admins(
                        self.bot, self.settings,
                        f"⚠️ مش عارف أعدّل بوستات القناة @{channel} للقالب الجديد. "
                        "من إعدادات القناة ← المشرفين ← البوت، فعّل «تعديل رسائل الآخرين».",
                    )
        await self.db.restyled(job["id"], result)
        return True
