"""Finds what an ad says about experience and working time."""
import re

from .places import PLACES, REMOTE
from .textnorm import normalize, strip_contacts

LABELS = {"full": "فول تايم", "part": "بارت تايم", "student": "يناسب الطلبة",
          "no_exp": "بدون خبرة", "exp": "محتاجة خبرة"}
WORK = {"part": "بارت تايم", REMOTE: "من البيت", "student": "يناسب الطلبة"}  # what a user can ask for

# The most years a job may ask for -> how the user says it.
EXPERIENCE = {0: "معنديش خبرة", 2: "سنة لسنتين", 5: "3 لـ 5 سنين", 99: "أكتر من 5 سنين"}

# All on normalised text: ة is ه, أ is ا, ئ is ي.
_NOT_NEEDED = re.compile(
    r"(?:بدون|من غير|دون|بلا|لا يشترط|لا تشترط|لا يلزم|مش شرط|مش لازم|غير مشترط)\s+(?:اي\s+|وجود\s+|سابق\s+)*(?:ال)?خبر(?:ه|ات)"
    r"|(?:ال)?خبره\s+(?:مش|غير|ليست|لا)\s+(?:شرط|مطلوبه|ضروريه|مهمه|تشترط|لازم|شرطا)"
    r"|(?:ال)?خبره\s+او\s+(?:بدون|من غير)"
    r"|حديثي?\s+(?:ال)?تخرج|no experience|without experience|entry.level|freshers?\b|fresh (?:grad|sales|agent)"
)
_PREFERRED = re.compile(r"(?:يفضل|يفضلو|يستحسن|preferred|preferably)\s+(?:\w+\s+){0,2}?(?:ال|ب)?(?:خبره|experience)")
_NEEDED = re.compile(r"(?<!\w)[وب]?(?:ال)?خبر(?:ه|ات)(?!\w)|\bexperienced?\b|\bsenior\b")
_PART = re.compile(r"\bpart.?time\b|بارت\s?تايم|دوام جزيي|نص(?:ف)? دوام|نص(?:ف)? يوم")
_FULL = re.compile(r"\bfull.?time\b|فول\s?تايم|(?:دوام|وقت) كامل")
_NOT_STUDENT = re.compile(r"(?:غير|لا|مش|ماعدا|ما عدا|عدا)\s+(?:\w+\s+)?(?:لل|ال)(?:طلبه|طلاب)")
_STUDENT = re.compile(
    r"(?<!\w)لل(?:طلبه|طلاب)(?!\w)|(?:يناسب|مناسب|متاح|يصلح)\s+(?:\w+\s+)?(?:ال)?(?:طلبه|طلاب)"
    r"|(?:طلبه|طلاب)\s+(?:ال)?جامع|\bundergrad"
)
# "شرح للطلاب" and "شؤون الطلاب" are about the work, not about who may apply.
_SCHOOL = re.compile(r"مدرس|معلم|تدريس|شرح|شوون|شيون|مشرف|teacher|instructor")


_WORDS = {"ثلاث": 3, "ثلاثه": 3, "تلات": 3, "اربع": 4, "اربعه": 4, "خمس": 5, "خمسه": 5}
_YEAR = r"(?:سنه|سنوات|سنين|اعوام|years?|yrs?)(?!\w)"
_COUNT = rf"(?:(?P<n>\d{{1,2}})\s*\+?(?:\s*(?:-|–|:|الي|ل|او|to)\s*\d{{1,2}})?\s*\+?\s*{_YEAR}|(?P<two>سنتين|عامين)|(?P<one>سنه)(?!\w))"
# Close to the word, in the same phrase, and never an age ("السن حتى 30 سنة") or an upper limit.
_YEARS_AFTER = re.compile(
    rf"(?:خبره|خبرات|experience)(?:(?!(?<!\w)(?:ال)?سن(?!\w)|حتي|\d)[^\n،,.;]){{0,30}}{_COUNT}")
_YEARS_BEFORE = re.compile(rf"(?<!\d){_COUNT}\s+(?:of\s+)?(?:ال)?(?:خبره|experience)")


def find_years(text: str) -> int | None:
    """The fewest years of experience an ad asks for: 0 when none, 1 when it gives no number, None when silent."""
    traits = find_traits(text)
    if "no_exp" in traits:
        return 0
    if "exp" not in traits:
        return None
    text = _PREFERRED.sub(" ", normalize(strip_contacts(text)))
    for word, number in _WORDS.items():
        text = re.sub(rf"(?<!\w){word}(?!\w)", str(number), text)
    found = [
        int(m["n"]) if m["n"] else 2 if m["two"] else 1
        for regex in (_YEARS_AFTER, _YEARS_BEFORE) for m in regex.finditer(text)
    ]
    return min((n for n in found if n <= 15), default=1)  # more than that is an age


def find_traits(text: str) -> list[str]:
    text = normalize(strip_contacts(text))
    found = set()
    rest = _NOT_NEEDED.sub(" ", text)
    if rest != text:
        found.add("no_exp")  # "بخبرة أو بدون" is open to both
    elif _NEEDED.search(_PREFERRED.sub(" ", text)):
        found.add("exp")
    if _PART.search(text):
        found.add("part")
    if _FULL.search(text):
        found.add("full")
    if _STUDENT.search(_NOT_STUDENT.sub(" ", text)) and not _SCHOOL.search(text):
        found.add("student")
    if REMOTE in PLACES.find(text):
        found.add(REMOTE)
    return [t for t in [*LABELS, REMOTE] if t in found]


def label(traits: list[str], years: int | None = None) -> str:
    """For the job message; working from home already shows beside the place."""
    names = {**LABELS, "exp": f"خبرة من {'سنتين' if years == 2 else f'{years} سنين'}"} if (years or 0) > 1 else LABELS
    return " • ".join(names[t] for t in traits if t in names)
