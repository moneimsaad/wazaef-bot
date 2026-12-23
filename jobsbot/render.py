import re
from datetime import datetime, timezone
from html import escape
from urllib.parse import quote

from aiogram.enums import ButtonStyle
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from .taxonomy import Taxonomy
from .textnorm import since

BODY_LIMIT = 3000


def job_message(job, taxonomy: Taxonomy) -> str:
    """HTML for one job: the channel's own post, under its number and with its age counted up to now.

    The text is cut before escaping, so tags never break.
    """
    body = re.sub(r"\n{3,}", "\n\n", job["body"].strip())
    shown = body if len(body) <= BODY_LIMIT else body[:BODY_LIMIT].rstrip() + "…"
    parts = [f"<b>{number}</b>"] if (number := job_number(job, taxonomy)) else []
    parts.append(escape(shown))
    # Links hidden behind words, or contacts that fell in the cut part.
    squeezed = shown.replace(" ", "").replace("-", "")
    link = whatsapp(job["contacts"])
    missing = [c for c in job["contacts"] if c not in shown and c not in squeezed and not (link and "wa.me/" in c)][:5]
    if missing:
        parts.append("📞 " + escape("\n".join(c[:200] for c in missing)))
    parts.append(f"نزل: {since(datetime.now(timezone.utc) - job['posted_at'] + job['ad_age'])}")
    if channel := re.match(r"https://t\.me/\w+(?=/\d+$)", job["source_url"] or ""):
        parts += ["لمزيد من الوظائف تابعنا على", channel[0]]
    return "\n\n".join(parts)


def job_number(job, taxonomy: Taxonomy) -> str:
    """"محاسبة #12". A job in several domains shows the ones this user follows."""
    found = [n.split() for n in job.get("numbers") or []]
    mine = [n for n in found if n[2] == "mine"] or found
    return " • ".join(f"{escape(taxonomy.by_key[key].short)} #{n}" for key, n, _ in mine[:3] if key in taxonomy.by_key)


def whatsapp(contacts: list[str]) -> str | None:
    """A chat link for the first Egyptian mobile. Built from digits only, so Telegram always accepts it."""
    for contact in contacts:
        if m := re.fullmatch(r"(?:(?:\+|00)?20|0)?(1[0125]\d{8})", contact):
            return f"https://wa.me/20{m.group(1)}"
        if m := re.fullmatch(r"(?:https?://)?wa\.me/\+?(\d{10,15})", contact):
            return f"https://wa.me/{m.group(1)}"
    return None


def share_link(job, username: str) -> str:
    """Opens Telegram's chat picker with a link that shows this job in the bot."""
    title = job["body"].strip().split("\n")[0].strip()[:100]
    link = f"https://t.me/{username}?start=job_{job['job_id']}"
    return f"https://t.me/share/url?url={quote(link, safe='')}&text={quote(f'💼 {title}', safe='')}"


def job_buttons(job, username: str | None, saved: bool = False, applied: bool = False) -> InlineKeyboardMarkup:
    def act(text, data):
        return InlineKeyboardButton(text=text, callback_data=data)

    row = []
    if link := whatsapp(job["contacts"]):
        row.append(InlineKeyboardButton(text="💬 واتساب", url=link))
    if job["source_url"]:
        row.append(InlineKeyboardButton(text="🔗 الإعلان", url=job["source_url"]))
    rows = [
        row,
        [act("⭐ محفوظة" if saved else "☆ احفظها", f"job:save:{job['job_id']}"),
         InlineKeyboardButton(
             text="✅ قدّمت عليها" if applied else "📮 قدّمت", callback_data=f"job:apply:{job['job_id']}",
             style=ButtonStyle.SUCCESS if applied else None)],
        ([InlineKeyboardButton(text="📤 شارك", url=share_link(job, username))] if username else [])
        + [act("🚩 بلّغ", f"job:report:{job['job_id']}")],
        [act("🎯 تخصصاتي", "new:mine")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=[r for r in rows if r])


REPORT_REASONS = {"scam": "🚨 نصب أو بيطلب فلوس", "closed": "🔒 الوظيفة اتقفلت", "topic": "🏷 مش تخصصي"}


def report_buttons(job_id: int) -> InlineKeyboardMarkup:
    rows = [(text, f"job:{reason}:{job_id}") for reason, text in REPORT_REASONS.items()]
    rows.append(("🔙 رجوع", f"job:back:{job_id}"))
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=text, callback_data=data)] for text, data in rows]
    )
