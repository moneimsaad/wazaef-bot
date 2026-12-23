"""Reads the public page of the channel (t.me/s/name), beside live updates.

Telegram does not send a bot the posts that the bot itself published, and it
drops updates that waited more than 24 hours. This reader catches both. A post
seen by the two paths is stored once.
"""
import asyncio
import logging
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser

import aiohttp
from aiogram import Bot

from .config import Settings
from .db import Database
from .ingest import Post, ingest
from .taxonomy import Taxonomy

log = logging.getLogger(__name__)
MAX_PAGES = 100
ALERT_AFTER = 10  # failed reads in a row


class _Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.posts: list[dict] = []
        self.depth = 0  # of <div> inside the text block being read

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        classes = (a.get("class") or "").split()
        if a.get("data-post"):
            self.posts.append({"id": int(a["data-post"].rsplit("/", 1)[1]), "text": "", "links": [], "date": None})
        elif not self.posts:
            return
        elif self.depth:
            if tag == "div":
                self.depth += 1
            elif tag == "br":
                self.posts[-1]["text"] += "\n"
            elif tag == "a" and (a.get("href") or "").startswith("http"):
                self.posts[-1]["links"].append(a["href"])
        elif tag == "div" and "tgme_widget_message_text" in classes and "js-message_reply_text" not in classes:
            self.depth = 1
        elif tag == "time" and a.get("datetime"):
            self.posts[-1]["date"] = datetime.fromisoformat(a["datetime"])

    def handle_endtag(self, tag):
        if tag == "div" and self.depth:
            self.depth -= 1

    def handle_data(self, data):
        if self.depth:
            self.posts[-1]["text"] += data


def parse_page(html: str) -> list[dict]:
    page = _Page()
    page.feed(html)
    return page.posts


async def fetch_page(session: aiohttp.ClientSession, name: str, before: int | None = None) -> str:
    params = {"before": before} if before else {}
    async with session.get(f"https://t.me/s/{name}", params=params, allow_redirects=False) as response:
        if response.status != 200:
            raise RuntimeError(f"HTTP {response.status}: is the channel public, with its web preview on?")
        return await response.text()


class WebReader:
    def __init__(self, bot: Bot, db: Database, settings: Settings, taxonomy: Taxonomy, tell_admins):
        self.bot, self.db, self.settings, self.taxonomy = bot, db, settings, taxonomy
        self.tell_admins = tell_admins
        self.pause = 1.0  # between pages

    async def run(self) -> None:
        chat_ids: dict[str, int] = {}
        failures = 0
        while True:
            for name in self.settings.web_channels:
                try:
                    if name not in chat_ids:
                        chat_ids[name] = (await self.bot.get_chat(f"@{name}")).id
                    await self.read(name, chat_ids[name])
                    failures = 0
                except Exception as e:
                    failures += 1
                    log.warning("reading t.me/s/%s failed (%s in a row): %r", name, failures, e)
                    if failures == ALERT_AFTER:
                        await self.tell_admins(self.bot, self.settings, f"⚠️ مش عارف أقرا صفحة القناة @{name}. راجع اللوج.")
            await asyncio.sleep(self.settings.web_interval)

    async def fetch(self, session: aiohttp.ClientSession, name: str, before: int | None) -> str:
        return await fetch_page(session, name, before)

    async def read(self, name: str, chat_id: int) -> None:
        """Store everything after the cursor; it moves only once all of it is stored."""
        cursor = await self.db.cursor(chat_id)
        now = datetime.now(timezone.utc)
        horizon = now - timedelta(days=self.settings.duplicate_window_days)
        found: dict[int, dict] = {}
        before = None
        timeout = aiohttp.ClientTimeout(total=30)
        async with aiohttp.ClientSession(timeout=timeout, trust_env=True) as session:
            for _ in range(MAX_PAGES):
                page = [p for p in parse_page(await self.fetch(session, name, before)) if not before or p["id"] < before]
                if not page:
                    break
                found.update({p["id"]: p for p in page if p["date"]})
                before = min(p["id"] for p in page)
                oldest = min((p["date"] for p in page if p["date"]), default=now)
                if before <= (cursor or 1) or oldest < horizon:
                    break
                await asyncio.sleep(self.pause)
        if not found and cursor is None:
            raise RuntimeError("no posts on the page")
        for mid in sorted(found):
            p = found[mid]
            if mid <= (cursor or 0) or p["date"] < horizon or not p["text"].strip():
                continue
            # The first read only archives, so nobody is flooded with old ads.
            fresh = cursor is not None or p["date"] > now - timedelta(minutes=10)
            post = Post(chat_id, mid, name, p["text"].strip(), p["date"], p["links"])
            await ingest(post, self.db, self.settings, self.taxonomy, fresh=fresh)
        await self.db.set_cursor(chat_id, max([cursor or 0, *found]))
