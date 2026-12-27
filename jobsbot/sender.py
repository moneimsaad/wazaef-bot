import asyncio
import logging
import time

from aiogram import Bot
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramNotFound,
    TelegramRetryAfter,
    TelegramServerError,
    TelegramUnauthorizedError,
)
from aiogram.types import LinkPreviewOptions

from . import cv
from .db import Database
from .render import job_buttons, job_message
from .taxonomy import Taxonomy
from .telegram import bot_name

log = logging.getLogger(__name__)
MAX_UNEXPECTED_ATTEMPTS = 5
MAX_BROADCAST_ATTEMPTS = 10


class RateLimiter:
    """Spaces sends evenly across workers; pause() holds all of them back."""

    def __init__(self, per_second: float):
        self.interval = 1 / per_second
        self.next_at = 0.0

    async def wait(self) -> None:
        while (delay := self.next_at - time.monotonic()) > 0:
            await asyncio.sleep(delay)
        self.next_at = time.monotonic() + self.interval

    def pause(self, seconds: float) -> None:
        self.next_at = max(self.next_at, time.monotonic() + seconds)


class Sender:
    def __init__(self, bot: Bot, db: Database, taxonomy: Taxonomy, rate: float, idle: float = 1.0):
        self.bot, self.db, self.taxonomy = bot, db, taxonomy
        self.limiter = RateLimiter(rate)
        self.idle = idle
        self.stopping = False

    async def run(self) -> None:
        while not self.stopping:
            try:
                worked = await self.step()
            except TelegramUnauthorizedError:
                raise  # The token is wrong or revoked: stop loudly.
            except Exception:
                log.exception("sender step failed")
                worked = False
            if not worked:
                await asyncio.sleep(self.idle)

    async def step(self) -> bool:
        """Send one due delivery. False when nothing is due."""
        # Wait first: claiming before a long 429 pause would let the lease run out.
        await self.limiter.wait()
        item = await self.db.claim() or await self.db.claim_broadcast()
        if item is None:
            return False
        is_job = "job_id" in item.keys()
        name = f"job {item['job_id']}" if is_job else f"broadcast {item['broadcast_id']}"
        attempts = item["attempts"]
        try:
            await (self._send_job(item) if is_job else self._send_broadcast(item))
        except TelegramRetryAfter as e:
            self.limiter.pause(e.retry_after + 1)
            await self.db.retry_later(item, e.retry_after + 1, str(e))
        except TelegramUnauthorizedError as e:
            await self.db.retry_later(item, 5, str(e))
            raise
        except (TelegramForbiddenError, TelegramNotFound) as e:
            await self._unreachable(item, e)
        except TelegramBadRequest as e:
            if "message to copy not found" in str(e).lower():
                log.error("%s: the admin deleted the message", name)
                await self.db.mark_failed(item, str(e))
                await self.db.stop_broadcast(item["broadcast_id"])
            elif "chat not found" in str(e).lower():
                await self._unreachable(item, e)
            else:
                log.error("%s refused by Telegram: %s", name, e)
                await self.db.mark_failed(item, str(e))
        except (TelegramNetworkError, TelegramServerError) as e:
            # A job keeps trying until it expires (JOB_TTL_DAYS); a broadcast has no expiry.
            if not is_job and attempts >= MAX_BROADCAST_ATTEMPTS:
                await self.db.mark_failed(item, str(e))
            else:
                await self.db.retry_later(item, min(5 * 2 ** min(attempts, 8), 900), str(e))
        except Exception as e:
            log.exception("unexpected error sending %s", name)
            if attempts >= MAX_UNEXPECTED_ATTEMPTS:
                await self.db.mark_failed(item, repr(e))
            else:
                await self.db.retry_later(item, 30 * attempts, repr(e))
        else:
            await self.db.mark_sent(item)
        return True

    async def _send_job(self, item) -> None:
        await self.bot.send_message(
            item["user_id"],
            job_message(item, self.taxonomy),
            parse_mode="HTML",
            reply_markup=job_buttons(item, await bot_name(self.bot), helper=await self.db.can_apply(item["user_id"])),
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )

    async def _send_broadcast(self, item) -> None:
        markup = cv.buttons(False, await bot_name(self.bot), home=False) if item["kind"] == "cv" else None  # a copy comes without its buttons
        await self.bot.copy_message(item["user_id"], item["from_chat_id"], item["message_id"], reply_markup=markup)

    async def _unreachable(self, item, error: Exception) -> None:
        await self.db.mark_failed(item, str(error))
        await self.db.deactivate(item["user_id"], "blocked")
