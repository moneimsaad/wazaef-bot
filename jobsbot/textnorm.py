"""Arabic normalisation, contact extraction and duplicate fingerprints."""
import hashlib
import re
import unicodedata

_MARKS = re.compile(r"[\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed\u0640\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
_LETTERS = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي", "ی": "ي", "ک": "ك"})
_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", re.ASCII)
_URL = re.compile(r"(?:https?://|www\.|wa\.me/|t\.me/)[^\s<>()\"']+", re.IGNORECASE)
_HANDLE = re.compile(r"(?<![\w.@/])@[A-Za-z]\w{4,31}\b", re.ASCII)
# A mobile without its leading 0 is accepted only when written as one run of
# digits, otherwise "10000-12000" (a salary) would look like a phone number.
_PHONE = re.compile(
    r"(?<![\d+])(?:"
    r"(?:(?:\+|00)?20[\s-]?1|01)[0125](?:[\s-]?\d){8}"
    r"|1[0125]\d{8}"
    r"|\+\d(?:[\s-]?\d){8,13}"
    r"|0[2-9]\d?[\s-]?\d{7,8}"
    r")(?!\d)"
)
_HOTLINE = re.compile(r"(?:الخط الساخن|خط ساخن|hotline)\D{0,15}(1\d{4})(?!\d)", re.IGNORECASE)

_FURNITURE = re.compile(
    r"\s*(?:لمزيد من الوظائف.*|وظيفتي \| وظايف مصر|(?:https?://)?t\.me/wazaef_egypt/?|نزل\s*:.*)\s*$", re.IGNORECASE
)
_AD_LINK = re.compile(r"لينك الإعلان\s*:\s*(https?://\S+)")
# Links that are not a way to apply: the original post, and Facebook in general.
_NOT_CONTACT = re.compile(r"facebook\.com|fb\.com|fb\.watch|t\.me/(?:wazaef_egypt|jopsegyptbot)", re.IGNORECASE)
_OWN_HANDLES = {"@wazaef_egypt", "@jopsegyptbot"}

# From RULES.md and FILTER_RULES.md, written on normalised text.
_NEGATED = re.compile(r"(?:بدون|من غير|مفيش|لا يوجد|لا توجد|بلا|ليس هناك)\s+(?:اي\s+)?(?:رسوم|اشتراك|مصاريف)\w*")
_RULES = re.compile(
    r"رسوم|اشتراك شهري|دفع مصاريف|مصاريف (?:تسجيل|تقديم|تدريب)|كورس مدفوع"
    r"|ارباح مضمونه|ربح مضمون|تسويق شبكي|\bmlm\b|كريبتو|crypto|فوركس|forex|عملات رقميه"
    r"|بيانات بنكيه|رقم الفيزا|تقفيل سبح|تعبيه من البيت"
    r"|bit\.ly|tinyurl|cutt\.ly|\bt\.co/|goo\.gl|is\.gd"
    r"|محتاج شغل|بدور علي (?:شغل|وظيفه)|ابحث عن (?:عمل|وظيفه)"
    r"|(?:العمل|للعمل|شغل|وظايف|فرص|سفر) (?:ب|في |الي |ل)?(?:ال)?(?:سعوديه|امارات|كويت|قطر|رياض|جده|دبي)\b"
)


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = _MARKS.sub("", text).translate(_LETTERS).translate(_DIGITS)
    return text.lower()


def strip_contacts(text: str) -> str:
    """Without this, "hr@company.com" would classify every ad as human resources."""
    for pattern in (_EMAIL, _URL, _HANDLE):
        text = pattern.sub(" ", text)
    return text


def is_contact(url: str) -> bool:
    return url.startswith(("http", "tel:", "mailto:", "tg:")) and not _NOT_CONTACT.search(url)


def extract_contacts(text: str) -> list[str]:
    text = unicodedata.normalize("NFKC", text).translate(_DIGITS)
    found = [m.group() for m in _EMAIL.finditer(text)]
    found += [u for m in _URL.finditer(text) if not _NOT_CONTACT.search(u := m.group().rstrip(".,،؛;"))]
    found += [m.group() for m in _HANDLE.finditer(text) if m.group().lower() not in _OWN_HANDLES]
    without_urls = _URL.sub(" ", text)
    found += [re.sub(r"[\s-]", "", m.group()) for m in _PHONE.finditer(without_urls)]
    found += [m.group(1) for m in _HOTLINE.finditer(without_urls)]
    return list(dict.fromkeys(found))


def clean_body(text: str) -> str:
    """Drop the channel's own footer and the "posted an hour ago" line, wrong by delivery time."""
    kept = [line for line in text.splitlines() if not _FURNITURE.match(line)]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()


def ad_link(text: str) -> str | None:
    m = _AD_LINK.search(text)
    return m.group(1).rstrip("/") if m else None


def broken_rule(text: str) -> bool:
    """True when an ad seems to break the channel's acceptance rules, so an admin looks at it."""
    return bool(_RULES.search(_NEGATED.sub(" ", normalize(text))))


def fingerprint(text: str) -> str:
    """Same ad link, or same text whatever its emoji and spacing, gives the same value."""
    if link := ad_link(text):
        return hashlib.sha256(link.encode()).hexdigest()
    letters = "".join(ch for ch in normalize(text) if ch.isalnum())
    return hashlib.sha256(letters.encode()).hexdigest()
