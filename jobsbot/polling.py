"""Long polling that confirms a batch to Telegram only after channel posts are stored.

aiogram's own polling confirms an update even when its handler failed, so a
short database outage would lose jobs.
"""
import asyncio
import logging
from collections import defaultdict
from collections.abc import Awaitable, Callable

from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramConflictError, TelegramRetryAfter, TelegramUnauthorizedError
from aiogram.types import Message, Update

log = logging.getLogger(__name__)
ALLOWED = ["message", "callback_query", "inline_query", "channel_post", "pre_checkout_query"]


class Poller:
    def __init__(self, bot: Bot, dp: Dispatcher, on_post: Callable[[Message], Awaitable[None]], retry: float = 5,
                 on_conflict: Callable[[], Awaitable[None]] | None = None):
        self.bot, self.dp, self.on_post, self.retry = bot, dp, on_post, retry
        self.on_conflict = on_conflict  # called once: another program polls with this token
        self.offset: int | None = None

    async def run(self) -> None:
        while True:
            try:
                await self.step()
            except TelegramUnauthorizedError:
                raise
            except TelegramConflictError as e:
                log.error("another program is using this token: %s", e)
                if self.on_conflict:
                    notify, self.on_conflict = self.on_conflict, None
                    await notify()
                await asyncio.sleep(self.retry)
            except TelegramRetryAfter as e:
                await asyncio.sleep(e.retry_after)
            except Exception:
                # The offset did not move, so the same updates come again.
                log.exception("polling failed, retrying")
                await asyncio.sleep(self.retry)

    async def step(self) -> None:
        updates = await self.bot.get_updates(
            offset=self.offset, timeout=25, allowed_updates=ALLOWED, request_timeout=40
        )
        if not updates:
            return
        by_user: dict[int, list[Update]] = defaultdict(list)
        for update in updates:
            if update.channel_post:
                await self.on_post(update.channel_post)
            else:
                event = update.message or update.callback_query or update.inline_query or update.pre_checkout_query
                sender = event.from_user if event else None
                by_user[sender.id if sender else 0].append(update)
        # Confirmed before the chat part runs, so a repeated toggle cannot undo itself.
        self.offset = updates[-1].update_id + 1
        await asyncio.gather(*(self._in_order(group) for group in by_user.values()))

    async def _in_order(self, updates: list[Update]) -> None:
        for update in updates:
            try:
                await self.dp.feed_update(self.bot, update)
            except Exception:
                log.exception("update %s failed", update.update_id)
