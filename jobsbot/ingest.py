import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from aiogram.types import Message

from .config import Settings
from .db import Database, NewJob
from .places import PLACES
from .taxonomy import Taxonomy
from .template import is_old_layout
from .textnorm import ad_age, broken_rule, clean_body, extract_contacts, fingerprint, is_contact
from .traits import find_traits, find_years

log = logging.getLogger(__name__)


@dataclass
class Post:
    chat_id: int
    message_id: int
    username: str | None  # of a public channel
    text: str
    date: datetime
    links: list[str] = field(default_factory=list)  # behind words

    @classmethod
    def from_message(cls, message: Message, text: str) -> "Post":
        entities = message.entities or message.caption_entities or []
        return cls(
            chat_id=message.chat.id,
            message_id=message.message_id,
            username=message.chat.username if message.chat.type == "channel" else None,
            text=text,
            date=message.date,
            links=[e.url for e in entities if e.type == "text_link" and e.url],
        )


async def ingest(
    post: Post, db: Database, settings: Settings, taxonomy: Taxonomy, *, fresh: bool = True, manual: bool = False
) -> str:
    """Classify and store one post. fresh=False only archives it, without sending."""
    body = clean_body(post.text)
    contacts = extract_contacts(body)
    contacts += [u for u in dict.fromkeys(post.links) if u not in contacts and is_contact(u)]
    # Our own description line repeats the field and would vote for it.
    said = re.sub(r"^📋 فرصة عمل.*$", "", body, flags=re.MULTILINE)
    topics = taxonomy.classify(said)
    if not body or (not contacts and not topics and not manual):
        return "ignored"  # A promo or a greeting, not an ad.
    if broken_rule(body):
        reason = "rules"
    else:
        reason = "no_topic" if not topics else "no_contact" if not contacts else None
    recent = post.date > datetime.now(timezone.utc) - timedelta(days=settings.job_ttl_days)
    job = NewJob(
        chat_id=post.chat_id,
        message_id=post.message_id,
        url=f"https://t.me/{post.username}/{post.message_id}" if post.username else None,
        body=body,
        contacts=contacts,
        fingerprint=fingerprint(body),
        topics=topics,
        review_reason=reason,
        posted_at=post.date,
        places=PLACES.find(said),
        traits=find_traits(body),
        min_years=find_years(body),
        ad_age=ad_age(post.text),
        restyle=bool(
            settings.channel_format and fresh and recent and post.username and is_old_layout(post.text, post.username)
        ),
    )
    job_id, status = await db.add_job(job, settings.duplicate_window_days, queue=fresh and recent)
    log.info("job chat=%s message=%s id=%s status=%s", post.chat_id, post.message_id, job_id, status)
    return status


async def ingest_channel_post(message: Message, db: Database, settings: Settings, taxonomy: Taxonomy) -> None:
    if not settings.is_source(message.chat.id, message.chat.username):
        log.warning("ignored post from channel %s (%s): not in SOURCE_CHANNELS", message.chat.id, message.chat.title)
        return
    text = message.text or message.caption
    if text and text.strip():
        await ingest(Post.from_message(message, text), db, settings, taxonomy)
