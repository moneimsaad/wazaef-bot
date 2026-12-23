"""Checks that the bot can really work: token, admins, channels, public page, database.

Admins get it with /check. Before the first start:
    docker compose run --rm bot python -m jobsbot.check
"""
import asyncio
import sys
from datetime import datetime, timezone

import aiohttp
import asyncpg
from aiogram import Bot
from aiogram.exceptions import ClientDecodeError, TelegramUnauthorizedError
from pydantic import ValidationError

from .config import Settings
from .web import fetch_page, parse_page

Result = tuple[bool, str]


async def check_token(bot: Bot) -> Result:
    try:
        me = await bot.get_me()
    except TelegramUnauthorizedError:
        return False, "التوكن غلط أو اتلغى. هات واحد جديد من @BotFather وحطه في BOT_TOKEN"
    except ClientDecodeError:  # Telegram accepted the token, with a reply this aiogram does not know
        return True, "التوكن شغال"
    except Exception as e:
        return False, f"مش عارف أوصل لتليجرام: {type(e).__name__}. راجع النت"
    return True, f"التوكن شغال: @{me.username}"


def check_admins(settings: Settings) -> Result:
    if settings.admin_ids:
        return True, f"عدد الأدمن: {len(settings.admin_ids)}"
    return False, "مفيش أدمن. ابعت /id للبوت وحط الرقم في ADMIN_IDS"


async def check_member(bot: Bot, channel: str) -> Result:
    chat = channel if channel.lstrip("-").isdigit() else f"@{channel}"
    try:
        member = await bot.get_chat_member(chat, bot.id)
    except Exception as e:
        return False, f"القناة {chat}: مش عارف أوصلها ({type(e).__name__}). راجع الاسم، وضيف البوت أدمن فيها"
    if member.status not in ("administrator", "creator"):
        return False, f"القناة {chat}: البوت مش أدمن فيها، فالبوستات الجديدة مش هتوصله لحظة نزولها"
    return True, f"القناة {chat}: البوت أدمن فيها"


async def check_page(channel: str) -> Result:
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20), trust_env=True) as session:
            posts = [p for p in parse_page(await fetch_page(session, channel)) if p["date"]]
    except Exception as e:
        return False, f"صفحة t.me/s/{channel}: مش بتفتح ({type(e).__name__}). لازم القناة تكون عامة"
    if not posts:
        return False, f"صفحة t.me/s/{channel}: مفيهاش بوستات"
    hours = int((datetime.now(timezone.utc) - max(p["date"] for p in posts)).total_seconds() // 3600)
    return True, f"صفحة t.me/s/{channel}: مقروءة، آخر بوست من {hours} ساعة"


async def run_checks(bot: Bot, settings: Settings) -> list[Result]:
    token = await check_token(bot)
    results = [token, check_admins(settings)]
    if not settings.source_channels:
        results.append((False, "مفيش قناة مصدر. حط @اسم_القناة في SOURCE_CHANNELS"))
    jobs = [check_page(c) for c in settings.web_channels]
    if token[0]:
        jobs += [check_member(bot, c) for c in sorted(settings.source_channels)]
    return results + list(await asyncio.gather(*jobs))


def report(results: list[Result]) -> str:
    return "\n".join(("✅ " if ok else "❌ ") + text for ok, text in results)


async def main() -> int:
    try:
        settings = Settings()
    except ValidationError as e:
        print(report([(False, f"قيمة ناقصة أو غلط في .env: {str(err['loc'][0]).upper()}") for err in e.errors()]))
        return 1
    async with Bot(settings.bot_token.get_secret_value()) as bot:
        results = await run_checks(bot, settings)
    try:
        await (await asyncpg.connect(settings.database_url.get_secret_value(), timeout=10)).close()
        results.append((True, "قاعدة البيانات شغالة"))
    except Exception as e:
        results.append((False, f"قاعدة البيانات مش بترد ({type(e).__name__}). راجع POSTGRES_PASSWORD"))
    print(report(results))
    return 0 if all(ok for ok, _ in results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
