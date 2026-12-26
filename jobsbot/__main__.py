import asyncio
import logging
import signal

import asyncpg
from aiogram import Bot, Dispatcher
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.types import BotCommandScopeChat

from .admin import ADMIN_COMMANDS
from .channel import ChannelEditor
from .check import report, run_checks
from .config import Settings
from .db import INSTANCE_LOCK, Database
from .direction import right_to_left_messages
from .groups import GROUPS
from .handlers import COMMANDS, build_router
from .ingest import ingest_channel_post
from .invite import Inviter
from .polling import Poller
from .sender import Sender
from .taxonomy import Taxonomy
from .telegram import tell_admins
from .wallet import PAY_TO, check_stars
from .web import WebReader

log = logging.getLogger("jobsbot")


async def tell_followed(bot: Bot, db: Database, taxonomy: Taxonomy) -> None:
    """Tell each admin which domains were added to their account because a subscriber chose them."""
    await db.follow_all()  # what was chosen while the bot was off, or imported
    for admin, domains in (await db.new_followed()).items():
        names = "، ".join(taxonomy.by_key[d].short for d in domains if d in taxonomy.by_key)
        try:
            await bot.send_message(admin, f"🎯 اتضاف لحسابك، لأن فيه مشتركين اختاروه: {names}")
        except Exception as e:
            log.warning("could not tell admin %s: %s", admin, e)


async def maintenance(bot: Bot, db: Database, settings: Settings, taxonomy: Taxonomy) -> None:
    reported, tick = 0, 0
    try:
        await db.housekeeping(settings.job_ttl_days)  # a heartbeat before the slower checks
        if problems := [r for r in await run_checks(bot, settings) if not r[0]]:
            log.warning("start-up checks failed:\n%s", report(problems))
            await tell_admins(bot, settings, f"⚠️ محتاج تراجع:\n{report(problems)}\n\nللفحص تاني: /check")
    except Exception:
        log.exception("start-up checks crashed")
    while True:
        try:
            await db.housekeeping(settings.job_ttl_days)
            await tell_followed(bot, db, taxonomy)
            for b in await db.finish_broadcasts():
                await tell_admins(
                    bot, settings, f"📣 الرسالة الجماعية #{b['id']} خلصت: وصلت لـ {b['sent']}، وفشلت مع {b['failed']}."
                )
            if tick % 30 == 0:
                waiting = await db.review_count()
                if waiting > reported:
                    await tell_admins(bot, settings, f"🔎 {waiting} إعلان محتاج مراجعة: /review")
                reported = waiting
        except Exception:
            log.exception("maintenance failed")
        if tick % 5 == 0:
            try:
                await check_stars(bot, db, settings)
            except Exception as e:
                log.warning("could not check the Stars payments: %s", e)
        tick += 1
        await asyncio.sleep(60)


async def connect(dsn: str) -> Database:
    for attempt in range(1, 31):
        try:
            return await Database.connect(dsn)
        except (OSError, asyncpg.CannotConnectNowError) as e:
            log.warning("database not ready (%s/30): %s", attempt, e)
            await asyncio.sleep(2)
    raise SystemExit("database unreachable")


async def main() -> None:
    settings = Settings()
    logging.basicConfig(level=settings.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    taxonomy = Taxonomy.load()
    dsn = settings.database_url.get_secret_value()
    db = await connect(dsn)
    guard = await asyncpg.connect(dsn)
    bot = Bot(settings.bot_token.get_secret_value(), session=AiohttpSession(timeout=30))
    bot.session.middleware(right_to_left_messages)
    try:
        # The lock lives as long as this connection, so it can never go stale.
        if not await guard.fetchval("SELECT pg_try_advisory_lock($1)", INSTANCE_LOCK):
            raise SystemExit("another copy of the bot is already running on this database")
        lost = asyncio.Event()
        guard.add_termination_listener(lambda _: lost.set())
        await db.migrate()
        db.admins = settings.admin_ids
        await db.seed_links(GROUPS)
        await db.seed_pay_to(PAY_TO)
        if moved := await db.apply_merges(taxonomy):
            log.info("moved the choices of %s users to merged specialties", moved)

        dp = Dispatcher(db=db, settings=settings, taxonomy=taxonomy)
        dp.include_router(build_router())
        await bot.delete_webhook(drop_pending_updates=False)
        await bot.set_my_commands(COMMANDS)
        for admin_id in settings.admin_ids:
            try:
                await bot.set_my_commands(COMMANDS + ADMIN_COMMANDS, scope=BotCommandScopeChat(chat_id=admin_id))
            except Exception as e:  # The admin has not opened the bot yet.
                log.warning("could not set the commands of admin %s: %s", admin_id, e)

        stop = asyncio.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                asyncio.get_running_loop().add_signal_handler(sig, stop.set)
            except NotImplementedError:  # Windows without Docker
                pass

        async def on_post(message):
            await ingest_channel_post(message, db, settings, taxonomy)

        async def on_conflict():
            await tell_admins(
                bot, settings, "🚨 فيه برنامج تاني شغال بنفس التوكن (غالبًا البوت القديم)، فالرسايل مش هتوصلني. اقفله."
            )

        sender = Sender(bot, db, taxonomy, settings.send_rate)
        stop_wait, lost_wait = asyncio.create_task(stop.wait()), asyncio.create_task(lost.wait())
        polling = asyncio.create_task(Poller(bot, dp, on_post, on_conflict=on_conflict).run())
        workers = [asyncio.create_task(sender.run()) for _ in range(settings.send_workers)]
        upkeep = asyncio.create_task(maintenance(bot, db, settings, taxonomy))
        reader = asyncio.create_task(WebReader(bot, db, settings, taxonomy, tell_admins).run())
        editor = asyncio.create_task(ChannelEditor(bot, db, settings, taxonomy, tell_admins).run())
        inviter = asyncio.create_task(Inviter(bot, db, settings, sender.limiter, tell_admins).run())
        everything = [stop_wait, lost_wait, polling, upkeep, reader, editor, inviter, *workers]
        log.info("bot started")
        await tell_admins(bot, settings, "✅ البوت اشتغل.")
        try:
            done, _ = await asyncio.wait(everything, return_when=asyncio.FIRST_COMPLETED)
            if stop_wait not in done:
                if lost_wait in done:
                    raise RuntimeError("lost the single-instance database connection")
                for task in done:
                    task.result()
        except Exception as e:
            log.critical("bot is stopping: %s", e, exc_info=True)
            await tell_admins(bot, settings, f"🚨 البوت وقف بسبب خطأ: {type(e).__name__}. راجع اللوج.")
            raise
        finally:
            # Let messages on the wire finish, so they are not sent again after a restart.
            sender.stopping = True
            await asyncio.wait(workers, timeout=8)
            for task in everything:
                task.cancel()
            await asyncio.gather(*everything, return_exceptions=True)
            log.info("bot stopped")
    finally:
        await bot.session.close()
        await guard.close()
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
