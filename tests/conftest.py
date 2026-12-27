import os
import time
import uuid
from datetime import datetime, timezone

import asyncpg
import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.methods import AnswerCallbackQuery, CopyMessage, EditMessageText, GetChatMember, GetMe, GetMyStarBalance, GetStarTransactions, GetUpdates, SendDocument, SendMessage, SendPhoto
from aiogram.types import Chat, ChatMemberLeft, ChatMemberMember, Message, StarAmount, StarTransactions, Update, User

from jobsbot.config import Settings
from jobsbot.db import Database
from jobsbot.handlers import build_router
from jobsbot.taxonomy import Taxonomy

DSN = os.environ.get("TEST_DATABASE_URL", "postgresql://postgres@127.0.0.1:5433/postgres")
ADMIN, CHANNEL = 999, -1001


class FakeTelegram(BaseSession):
    """Stands in for Telegram: records calls, and raises whatever `errors` holds."""

    def __init__(self):
        super().__init__()
        self.calls, self.errors, self.updates, self.offsets, self.n = [], [], [], [], 1000

    async def close(self):
        pass

    async def stream_content(self, *a, **k):
        yield b""

    members = frozenset()  # who is in the channel
    member_error = None
    payments = ()  # Telegram's list of Stars payments
    live = False  # inline mode, as set in @BotFather

    async def make_request(self, bot, method, timeout=None):
        if isinstance(method, GetUpdates):
            self.offsets.append(method.offset)
            return [u for u in self.updates if method.offset is None or u.update_id >= method.offset]
        if isinstance(method, GetMe):
            return User(id=1, is_bot=True, first_name="B", username="TestBot", supports_inline_queries=self.live)
        if isinstance(method, GetChatMember):
            if self.member_error:
                raise self.member_error(method)
            person = User(id=method.user_id, is_bot=False, first_name=f"عضو {method.user_id}")
            return (ChatMemberMember if method.user_id in self.members else ChatMemberLeft)(user=person)
        if isinstance(method, GetMyStarBalance):
            return StarAmount(amount=70)
        if isinstance(method, GetStarTransactions):
            return StarTransactions(transactions=list(self.payments[method.offset or 0:]))
        if self.errors and isinstance(method, (SendMessage, CopyMessage, SendDocument)):
            error = self.errors.pop(0)
            if error:
                raise error(method)
        self.calls.append(method)
        if isinstance(method, (SendMessage, EditMessageText)):
            self.n += 1
            return Message(message_id=self.n, date=datetime.now(timezone.utc), chat=Chat(id=method.chat_id, type="private"))
        if isinstance(method, SendPhoto):
            self.n += 1
            chat = Chat(id=method.chat_id if isinstance(method.chat_id, int) else -5, type="private")
            return Message(message_id=self.n, date=datetime.now(timezone.utc), chat=chat)
        return True

    def sent(self, chat_id=None):
        return [c.text for c in self.calls if isinstance(c, SendMessage) and chat_id in (None, c.chat_id)]

    def last_view(self):
        return [c for c in self.calls if isinstance(c, (SendMessage, EditMessageText))][-1]

    def alerts(self):
        return [c.text for c in self.calls if isinstance(c, AnswerCallbackQuery)]


@pytest.fixture(scope="session")
def taxonomy():
    return Taxonomy.load()


@pytest.fixture
def settings():
    return Settings(_env_file=None, bot_token="1:x", database_url=DSN, admin_ids=str(ADMIN), source_channels=f"{CHANNEL},@Jobs_EG")


REACT, ANGULAR, FRONTEND = "f9.s1.c1", "f9.s1.c2", "f9.s1"
PROGRAMMING, ENGINEERING, CIVIL = "f9", "f75", "f75.s1"


@pytest.fixture
async def db():
    """A fresh schema per test, dropped afterwards."""
    schema = "t_" + uuid.uuid4().hex
    con = await asyncpg.connect(DSN)
    await con.execute(f"CREATE SCHEMA {schema}")
    database = await Database.connect(DSN, server_settings={"search_path": schema})
    await database.migrate()
    await database.set_admins({ADMIN})
    yield database
    await database.close()
    await con.execute(f"DROP SCHEMA {schema} CASCADE")
    await con.close()


@pytest.fixture
def tg():
    return FakeTelegram()


@pytest.fixture
def bot(tg):
    return Bot("1:x", session=tg)


@pytest.fixture
def dp(db, settings, taxonomy):
    d = Dispatcher(db=db, settings=settings, taxonomy=taxonomy)
    d.include_router(build_router())
    return d


class Factory:
    def __init__(self):
        self.n = 0

    def _message(self, chat, user=None, **extra):
        self.n += 1
        raw = {"message_id": self.n, "date": int(time.time()), "chat": chat, **extra}
        if "reply_to" in raw:
            raw["reply_to_message"] = {"message_id": raw.pop("reply_to"), "date": 1, "chat": chat, "text": "x"}
        if user:
            raw["from"] = {"id": user, "is_bot": False, "first_name": "U"}
        return raw

    def text(self, user, text, **extra):
        if text.startswith("/"):
            extra["entities"] = [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}]
        m = self._message({"id": user, "type": "private"}, user, text=text, **extra)
        return Update.model_validate({"update_id": self.n, "message": m})

    def press(self, user, data):
        m = self._message({"id": user, "type": "private"}, text="menu")
        return Update.model_validate({"update_id": self.n, "callback_query": {
            "id": str(self.n), "from": {"id": user, "is_bot": False, "first_name": "U"},
            "chat_instance": "1", "data": data, "message": m}})

    def photo(self, user, uid="u1", **extra):
        size = {"file_id": f"file-{uid}", "file_unique_id": uid, "width": 9, "height": 9}
        return Update.model_validate({"update_id": self.n + 1, "message": self._message({"id": user, "type": "private"}, user, **extra, photo=[size])})

    def file(self, user, name):
        doc = {"file_id": f"file-{name}", "file_unique_id": name, "file_name": name}
        return Update.model_validate({"update_id": self.n + 1, "message": self._message({"id": user, "type": "private"}, user, document=doc)})

    def checkout(self, user, payload, stars):
        self.n += 1
        return Update.model_validate({"update_id": self.n, "pre_checkout_query": {
            "id": str(self.n), "from": {"id": user, "is_bot": False, "first_name": "U"},
            "currency": "XTR", "total_amount": stars, "invoice_payload": payload}})

    def paid(self, user, payload, stars, charge):
        return Update.model_validate({"update_id": self.n + 1, "message": self._message({"id": user, "type": "private"}, user, successful_payment={
            "currency": "XTR", "total_amount": stars, "invoice_payload": payload,
            "telegram_payment_charge_id": charge, "provider_payment_charge_id": ""})})

    def typing(self, user, text, chat_type="sender"):
        self.n += 1
        return Update.model_validate({"update_id": self.n, "inline_query": {
            "id": str(self.n), "from": {"id": user, "is_bot": False, "first_name": "U"},
            "query": text, "offset": "", "chat_type": chat_type}})

    def post(self, text, chat_id=CHANNEL, username=None, field="text", **extra):
        chat = {"id": chat_id, "type": "channel", "title": "c"}
        if username:
            chat["username"] = username
        m = self._message(chat, **{field: text}, **extra)
        return Update.model_validate({"update_id": self.n, "channel_post": m})


@pytest.fixture
def make():
    return Factory()


@pytest.fixture
def feed(dp, bot):
    async def run(*updates):
        for u in updates:
            await dp.feed_update(bot, u)
    return run


@pytest.fixture
def say(feed, make):
    async def run(user, *texts):
        for t in texts:
            await feed(make.text(user, t))
    return run


@pytest.fixture
def tap(feed, make):
    async def run(user, *data):
        for d in data:
            await feed(make.press(user, d))
    return run
