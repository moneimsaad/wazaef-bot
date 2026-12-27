"""The one layout of a job, in the bot and in the channel.

parse() reads an ad in any of the channel's formats, this one included, and
layout() writes it. Nothing is invented: the description only gathers what the
ad says (field, governorate, pay).
"""
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from html import escape
from zoneinfo import ZoneInfo

from .places import PLACES, REMOTE
from .taxonomy import Taxonomy
from .textnorm import extract_contacts, normalize, since, valid_url

TEXT_LIMIT, TITLE_LIMIT = 2200, 200
CAIRO = ZoneInfo("Africa/Cairo")
FOOTER = "لمزيد من الوظائف تابعنا على"
DATE_LABEL = "تاريخ نشر الوظيفة"
_MONTHS = "يناير فبراير مارس أبريل مايو يونيو يوليو أغسطس سبتمبر أكتوبر نوفمبر ديسمبر".split()
_ARABIC_DIGITS = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")

_LINE = re.compile(r"^\s*(📞|📩|📧|📝|🔗|💼|📋|🏢|📍)\ufe0f?\s*(.*)$")
_LABEL = re.compile(r"^(?:واتساب|رابط التقديم|نموذج التقديم|تقديم|(?:ال)?[اإ]يميل|لينك ال[إا]علان|رابط ال[إا]علان)\s*[:/]?\s*(?=\S)")
_FIELDS = {"📞": "phones", "📩": "whatsapp", "📧": "emails", "📝": "forms", "🔗": "links"}
_PAY = re.compile(
    r"\d{3}|راتب|مرتب|رواتب|جنيه|عمول|حوافز|حافز|بونص|تفاوض|يحدد|دخل|سعر|قبض|\bk\b|net\b|gross|salary|commission|egp|bonus"
)
_PAY_WORD = re.compile(r"^(?:(?:ال)?(?:راتب|مرتب)(?!\w))\s*:?\s*")
# "في مجال ..." for domains whose own name is a list of people, or two words that both take "ال".
_FIELD_NAMES = {
    "f51": "الإنتاج والتعبئة", "f39": "القيادة والتوصيل", "f53": "الصيانة الفنية", "f82": "البيع في المحلات",
    "f62": "الخدمات المنزلية", "f5": "الطب", "f3": "الدعم النفسي والاجتماعي", "f33": "خدمة العملاء والكول سنتر",
    "f71": "الموارد البشرية", "f42": "السوبر ماركت", "f7": "الخدمات المكتبية", "f13": "خدمات العقارات",
    "f27": "التلي سيلز", "f49": "العلاج الطبيعي", "f2": "الأجهزة الطبية", "f4": "الإدارة الطبية", "f36": "الرعاية المنزلية",
    "f50": "العلاقات العامة", "f23": "التصميم الداخلي", "f61": "المساحة", "f55": "الكهرباء الصناعية", "f67": "المعدات الثقيلة",
    "f24": "تصنيع الأغذية", "f45": "صناعة الأدوية", "f44": "التخليص الجمركي", "f79": "الطاقة الشمسية",
    "f86": "التجارة الإلكترونية", "f84": "إدارة المشروعات والتشغيل", "f60": "المخازن والشحن", "f48": "العقارات",
}
_COMPANY = re.compile(r"^(?:شركة|مؤسسة|مصنع|مطعم|مطاعم|مستشفى|صيدلي|عيادات|عيادة|مكتب|محل|مجموعة|فندق|معرض|مدرسة|[A-Za-z])")


@dataclass
class Ad:
    title: str = ""
    extra: str = ""  # what followed the dash in the title, mostly the pay
    description: str = ""  # written by whoever posted it
    company: str = ""
    place: str = ""
    text: list[str] = field(default_factory=list)  # the other lines, as they are
    phones: list[str] = field(default_factory=list)
    whatsapp: list[str] = field(default_factory=list)
    emails: list[str] = field(default_factory=list)
    forms: list[str] = field(default_factory=list)
    links: list[str] = field(default_factory=list)


def parse(body: str) -> Ad:
    ad, plain = Ad(), []
    for raw in body.strip().splitlines():
        line = raw.strip()
        m = _LINE.match(line)
        if not m or not m[2]:
            plain.append(line)
            continue
        icon, value = m[1], m[2]
        if icon in _FIELDS:
            value = _LABEL.sub("", value)
            # A sentence behind an icon ("📝 المستندات المطلوبة") is part of the text.
            if icon == "📩" and "@" in value:
                ad.emails.append(value)
            elif extract_contacts(value) or re.search(r"https?://|\d{5}", value):
                getattr(ad, _FIELDS[icon]).append(value)
            else:
                plain.append(line)
        elif icon == "💼" and not ad.title:
            ad.title = value
        elif icon == "📋":
            ad.description = value
        elif icon == "🏢":
            ad.company = value
        elif icon == "📍":
            ad.place = value
        else:
            plain.append(line)
    while plain and not plain[0]:
        plain.pop(0)
    if not ad.title and plain and len(plain[0]) <= TITLE_LIMIT:
        ad.title = plain.pop(0)
    head, dash, extra = ad.title.partition(" — ")
    if dash and head.strip():
        ad.title, ad.extra = head.strip(), extra.strip()
    details = [line for line in plain if line]
    if len(details) <= 2 and all(len(line) <= 90 and not extract_contacts(line) for line in details):
        # The channel writes the company, then the area; either may be missing.
        for i, line in enumerate(details):
            if not ad.place and not _COMPANY.match(line) and (PLACES.find(line) or i == 1):
                ad.place = line
            elif not ad.place and i == len(details) - 1 and PLACES.find(line) and not re.match("(?:شركة|مصنع|مطعم)", line):
                ad.place = line
            elif not ad.company and (_COMPANY.match(line) or len(details) == 2):
                ad.company = line
            else:
                ad.text.append(line)
    else:
        ad.text = plain
    return ad


def short_title(body: str) -> str:
    """The job's name alone, for lists and shared links."""
    ad = parse(body)
    return ad.title or next((line for line in ad.text if line), "وظيفة")


def _definite(name: str) -> str:
    """محاسبة -> المحاسبة، أمن وحراسة -> الأمن والحراسة. Longer names stay as they are."""
    words = name.split()
    if all(re.fullmatch("[\u0621-\u064a]+", w) for w in words) and all(w.startswith("و") for w in words[1:]):
        return " ".join([f"ال{words[0]}", *(f"وال{w[1:]}" for w in words[1:])])
    return name


def pay_of(ad: Ad) -> str:
    """What the ad says about the pay, or nothing."""
    pay = ad.extra if ad.extra and _PAY.search(normalize(ad.extra)) else ad.description.partition("الراتب: ")[2]
    return re.sub(r"(?<=\d)\s*[-–]\s*(?=\d)", " لـ ", pay)  # Telegram takes "19000-21500" for a phone number


def describe(ad: Ad, topics, places: list[str], taxonomy: Taxonomy) -> str:
    """One short line: "فرصة عمل في مجال المحاسبة في القاهرة. الراتب: 8,000 جنيه"."""
    if ad.description:
        return ad.description
    domains = [taxonomy.by_key[k] for k in dict.fromkeys(t.split(".")[0] for t in topics) if k in taxonomy.by_key][:2]
    # The area line is surer than the whole ad: "شركة الشروق" is not in Shorouk.
    places = (PLACES.find(ad.place) if ad.place else []) or places
    names = [PLACES.names[k] for k in places if k in PLACES.names]
    line = ""
    if domains:
        line = f"فرصة عمل في مجال {' و'.join(_FIELD_NAMES.get(d.key) or _definite(d.short) for d in domains)}"
    elif names or REMOTE in places:
        line = "فرصة عمل"
    if line and REMOTE in places:
        line += " من البيت"
    elif line and 0 < len(names) <= 3:
        line += f" في {' و'.join(names)}"
    extra = ad.extra
    if extra and _PAY.search(normalize(extra)):
        extra = f"الراتب: {_PAY_WORD.sub('', extra) or extra}" if not extra.startswith(("رواتب", "مرتبات")) else extra
    return ". ".join(part for part in (line, extra) if part)


def day_of(moment: datetime) -> str:
    local = moment.astimezone(CAIRO)
    return f"{local.day} {_MONTHS[local.month - 1]} {local.year}".translate(_ARABIC_DIGITS)


def posted_on(moment: datetime) -> str:
    """٢٤ ديسمبر ٢٠٢٦ ؛ ١٢:٣٠م. The hour is an estimate, so it is given to the half hour."""
    local = moment.astimezone(CAIRO)
    clock = f"{local.hour % 12 or 12}:{local.minute // 30 * 30:02d}{'ص' if local.hour < 12 else 'م'}"
    return f"{day_of(moment)} ؛ {clock}".translate(_ARABIC_DIGITS)


def whatsapp(contacts: list[str]) -> str | None:
    """A chat link for the first Egyptian mobile. Built from digits only, so Telegram always accepts it."""
    for contact in contacts:
        if m := re.fullmatch(r"(?:(?:\+|00)?20|0)?(1[0125]\d{8})", contact):
            return f"https://wa.me/20{m.group(1)}"
        if m := re.fullmatch(r"(?:https?://)?wa\.me/\+?(\d{10,15})", contact):
            return f"https://wa.me/{m.group(1)}"
    return None


def reach(contacts: list[str]) -> str | None:
    """Where a CV can be sent for the user: the company's WhatsApp, or else its email."""
    return whatsapp(contacts) or next((c for c in contacts if re.fullmatch(r"[^\s@/]+@[^\s@/]+\.[A-Za-z]{2,}", c)), None)


def apply_link(body: str, contacts: list[str]) -> str | None:
    """Where the apply button goes: WhatsApp, or else the application form."""
    if link := whatsapp(contacts):
        return link
    return next((url for form in parse(body).forms if (url := valid_url(form))), None)


def layout(
    body: str, contacts: list[str], topics, places: list[str], taxonomy: Taxonomy,
    posted_at: datetime, ad_age: timedelta, channel: str | None = None, number: str = "",
) -> str:
    """HTML. Text is cut before escaping, so tags never break."""
    ad = parse(body)
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(ad.text)).strip()
    if len(text) > TEXT_LIMIT:
        text = text[:TEXT_LIMIT].rstrip() + "…"
    head = [f"💼 <b>{escape(ad.title)}</b>"] if ad.title else []
    if about := describe(ad, topics, places, taxonomy):
        head.append(f"📋 {escape(about[:300])}")
    where = [f"🏢 {escape(ad.company)}"] if ad.company else []
    if ad.place:
        where.append(f"📍 {escape(ad.place)}")

    def show(icon: str, label: str, values: list[str]) -> list[str]:
        return [f"{icon} {label}{escape(v[:300])}" for v in values[:3]]

    chat = whatsapp(contacts)
    reach = show("📞", "", ad.phones)
    reach += show("📩", "رابط التقديم / ", [chat] if chat else ad.whatsapp)
    reach += show("📝", "نموذج التقديم / " if chat else "رابط التقديم / ", ad.forms)
    reach += show("📧", "الإيميل / ", ad.emails)
    # Links hidden behind words, or contacts that fell in the cut part.
    shown = re.sub(r"[\s-]", "", " ".join([ad.title, text, *ad.phones, *ad.forms, *ad.emails, *ad.links]))
    missing = [c for c in contacts if re.sub(r"[\s-]", "", c) not in shown and "wa.me/" not in c]
    reach += show("📞", "", missing[:5])

    age = datetime.now(timezone.utc) - posted_at + ad_age
    groups = [
        [f"<b>{escape(number)}</b>"] if number else [], head, where, [escape(text)] if text else [], reach,
        show("🔗", "رابط الإعلان / ", ad.links[:1]),
        [f"⏳ نزل: {since(age)}", f"🗓 {DATE_LABEL} / {posted_on(posted_at - ad_age)}"],
        [FOOTER, f"https://t.me/{channel}"] if channel else [],
    ]
    return "\n\n".join("\n".join(g) for g in groups if g)


def is_old_layout(text: str, channel: str) -> bool:
    """A job the channel posted in its earlier format. Anything else in the channel is left alone."""
    return (
        FOOTER in text and f"t.me/{channel}".lower() in text.lower() and DATE_LABEL not in text
        and bool(re.search(r"^\s*(?:📞|📩|📧|📝)", text, re.MULTILINE)) and "🔗" in text
    )
