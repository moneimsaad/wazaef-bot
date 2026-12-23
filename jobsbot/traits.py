"""Finds what an ad says about experience and working time."""
import re

from .places import PLACES, REMOTE
from .textnorm import normalize, strip_contacts

LABELS = {"full": "فول تايم", "part": "بارت تايم", "student": "يناسب الطلبة",
          "no_exp": "بدون خبرة", "exp": "محتاجة خبرة"}
WORK = {"part": "بارت تايم", REMOTE: "من البيت", "student": "يناسب الطلبة"}  # what a user can ask for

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


def label(traits: list[str]) -> str:
    """For the job message; working from home already shows beside the place."""
    return " • ".join(LABELS[t] for t in traits if t in LABELS)
