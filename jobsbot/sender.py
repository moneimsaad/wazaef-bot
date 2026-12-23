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

from .db import Database
from .render import job_buttons, job_message
from .taxonomy import Taxonomy

log = logging.getLogger(__name__)
MAX_UNEXPECTED_ATTEMPTS = 5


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
        item = await self.db.claim()
        if item is None:
            return False
        user_id, job_id, attempts = item["user_id"], item["job_id"], item["attempts"]
        try:
            await self.bot.send_message(
                user_id,
                job_message(item, item["topics"], self.taxonomy),
                parse_mode="HTML",
                reply_markup=job_buttons(item),
                link_preview_options=LinkPreviewOptions(is_disabled=True),
            )
        except TelegramRetryAfter as e:
            self.limiter.pause(e.retry_after + 1)
            await self.db.retry_later(user_id, job_id, e.retry_after + 1, str(e))
        except TelegramUnauthorizedError as e:
            await self.db.retry_later(user_id, job_id, 5, str(e))
            raise
        except (TelegramForbiddenError, TelegramNotFound) as e:
            await self._unreachable(user_id, job_id, e)
        except TelegramBadRequest as e:
            if "chat not found" in str(e).lower():
                await self._unreachable(user_id, job_id, e)
            else:
                log.error("job %s refused by Telegram: %s", job_id, e)
                await self.db.mark_failed(user_id, job_id, str(e))
        except (TelegramNetworkError, TelegramServerError) as e:
            # Keeps trying until the job itself expires (JOB_TTL_DAYS).
            await self.db.retry_later(user_id, job_id, min(5 * 2 ** min(attempts, 8), 900), str(e))
        except Exception as e:
            log.exception("unexpected error sending job %s", job_id)
            if attempts >= MAX_UNEXPECTED_ATTEMPTS:
                await self.db.mark_failed(user_id, job_id, repr(e))
            else:
                await self.db.retry_later(user_id, job_id, 30 * attempts, repr(e))
        else:
            await self.db.mark_sent(user_id, job_id)
        return True

    async def _unreachable(self, user_id: int, job_id: int, error: Exception) -> None:
        await self.db.mark_failed(user_id, job_id, str(error))
        await self.db.deactivate(user_id, "blocked")
