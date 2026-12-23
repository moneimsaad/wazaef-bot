import re
from html import escape
from urllib.parse import quote

from aiogram.enums import ButtonStyle
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from .places import PLACES
from .taxonomy import Taxonomy
from .traits import label as traits_label

BODY_LIMIT = 3000
_WHATSAPP_LINE = re.compile(r"^[^\w\n]*واتساب\s*:\s*(?:https?://)?wa\.me/\S+\s*$", re.MULTILINE)


def job_message(job, topics, taxonomy: Taxonomy) -> str:
    """HTML for one job. The text is cut before escaping, so tags never break."""
    link = whatsapp(job["contacts"])
    # The WhatsApp line is replaced by a button.
    body = _WHATSAPP_LINE.sub("", job["body"]).strip() if link else job["body"].strip()
    body = re.sub(r"\n{3,}", "\n\n", body)
    shown = body if len(body) <= BODY_LIMIT else body[:BODY_LIMIT].rstrip() + "…"
    title, _, rest = shown.partition("\n")
    fields = " • ".join(dict.fromkeys(taxonomy.domain(t).short for t in topics if t in taxonomy.by_key))
    parts = [f"💼 <b>{escape(title.strip())}</b>"]
    if fields:
        parts.append(f"🏷 <i>{escape(fields)}</i>")
    if job["places"]:
        parts.append(f"📍 {PLACES.label(job['places'][:4])}")
    if traits := traits_label(job["traits"], job["min_years"]):
        parts.append(f"🕒 {traits}")
    if rest.strip():
        parts += ["", escape(rest.strip())]
    # Links hidden behind words, or contacts that fell in the cut part.
    squeezed = shown.replace(" ", "").replace("-", "")
    missing = [c for c in job["contacts"] if c not in shown and c not in squeezed and not (link and "wa.me/" in c)][:5]
    if missing:
        parts += ["", "📞 " + escape("\n".join(c[:200] for c in missing))]
    return "\n".join(parts)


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
