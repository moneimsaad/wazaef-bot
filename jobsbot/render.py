import re
from urllib.parse import quote

from aiogram.enums import ButtonStyle
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from .taxonomy import Taxonomy
from .template import apply_link, layout, reach, short_title
from .textnorm import ad_link, valid_url


def job_message(job, taxonomy: Taxonomy) -> str:
    """HTML for one job: the channel's layout, under the job's number."""
    channel = re.match(r"https://t\.me/(\w+)/\d+$", job["source_url"] or "")
    return layout(
        job["body"], job["contacts"], job["topics"], job["places"], taxonomy, job["posted_at"], job["ad_age"],
        channel[1] if channel else None, job_number(job, taxonomy),
    )


def job_number(job, taxonomy: Taxonomy) -> str:
    """"محاسبة #12". A job in several domains shows the ones this user follows."""
    found = [n.split() for n in job.get("numbers") or []]
    mine = [n for n in found if n[2] == "mine"] or found
    return " • ".join(f"{taxonomy.by_key[key].short} #{n}" for key, n, _ in mine[:3] if key in taxonomy.by_key)


def share_link(job, username: str) -> str:
    """Opens Telegram's chat picker with a link that shows this job in the bot."""
    title = short_title(job["body"])[:100]
    link = f"https://t.me/{username}?start=job_{job['job_id']}"
    return f"https://t.me/share/url?url={quote(link, safe='')}&text={quote(f'💼 {title}', safe='')}"


def job_buttons(job, username: str | None, saved: bool = False, applied: bool = False,
                helper: bool = False) -> InlineKeyboardMarkup:
    """helper: this user can have the CV sent for them (apply.py)."""
    def act(text, data):
        return InlineKeyboardButton(text=text, callback_data=data)

    row = []
    if link := apply_link(job["body"], job["contacts"]):
        row.append(InlineKeyboardButton(text="📩 رابط التقديم", url=link))
    if link := valid_url(ad_link(job["body"]) or "") or job["source_url"]:
        row.append(InlineKeyboardButton(text="🔗 رابط الإعلان", url=link))
    rows = [
        row,
        [InlineKeyboardButton(text="📨 قدّملي عليها", callback_data=f"ap:job:{job['job_id']}", style=ButtonStyle.PRIMARY)]
        if helper and reach(job["contacts"]) else [],
        [InlineKeyboardButton(
            text="✅ محفوظة" if saved else "⭐ احفظها", callback_data=f"job:save:{job['job_id']}",
            style=ButtonStyle.SUCCESS if saved else None),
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
