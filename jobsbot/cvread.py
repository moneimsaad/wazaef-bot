"""Reads the name and the mobile from a CV file, so the user is not asked for them.

The file comes from a stranger, so it is parsed in a process of its own, with little memory and time. What cannot be
read for sure (a scan, letters in reverse) is left out, and the bot asks for it."""
import asyncio
import io
import json
import logging
import re
import sys
import unicodedata
import zipfile

from aiogram import Bot

log = logging.getLogger(__name__)
LARGEST, SECONDS = 10_000_000, 15
_PHONE = re.compile(r"(?a)(?<!\d)(?:(?:\+|00)?20[\s-]?|0)(1[0125](?:[\s.-]?\d){8})(?!\d)")
_LABEL = re.compile(r"^\s*(?:(?:ال)?اسم(?:\s+بالكامل)?|full name|name)\s*[:：/-]\s*", re.I)
_NOT_A_NAME = re.compile(
    r"\b(?:curriculum|vitae|resume|cv|profile|summary|objective|contact|personal|information|details|data|address|education|experience|skills|"
    r"phone|mobile|email|engineer|accountant|manager|developer|designer|teacher|specialist|sales|senior|junior|assistant|officer|"
    r"supervisor|representative|technician|nurse|doctor|pharmacist|driver|egypt|cairo|giza|alexandria|street|university|faculty|bachelor)\b"
    r"|سير[هة]|ذاتي|بيانات|شخصي|معلومات|عنوان|موبايل|تليفون|هاتف|ايميل|بريد|مؤهل|خبر[ةه]|خبرات|مهارات|تعليم|هدف|ملخص|نبذ[ةه]|"
    r"محاسب|مهندس|مدير|مدرس|معلم|دكتور|طبيب|صيدلي|مندوب|مبيعات|اخصائي|أخصائي|مشرف|فني|سائق|سكرتير|موظف|مطور|مصمم|ممرض|محام|"
    r"جامع[ةه]|كلي[ةه]|بكالوريوس|دبلوم|شارع|القاهرة|الجيزة|الإسكندرية|محافظ[ةه]", re.I)


def text_of(content: bytes) -> str:
    if content[:5] == b"%PDF-" or b"%PDF-" in content[:1024]:
        from pypdf import PdfReader
        return "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(content)).pages[:3])
    if content[:2] == b"PK":  # Word
        with zipfile.ZipFile(io.BytesIO(content)) as z, z.open("word/document.xml") as f:
            xml = f.read(5_000_000).decode("utf-8", "ignore")
        return unescape(re.sub(r"<[^>]+>", "", re.sub(r"</w:p>|<w:br/?>|<w:tab/>", "\n", xml)))
    return ""


def unescape(text: str) -> str:
    from html import unescape as plain
    return plain(text)


def reversed_letters(text: str) -> bool:
    """Some programs write Arabic into a PDF backwards. These two letters only ever end a word."""
    words = re.findall("[\u0621-\u064a]{3,}", text)
    return sum(w[0] in "ةى" for w in words) > sum(w[-1] in "ةى" for w in words)


def name_in(text: str) -> str | None:
    lines = [" ".join(line.split()) for line in text.splitlines() if line.strip()]
    labelled = [_LABEL.sub("", line) for line in lines[:40] if _LABEL.match(line)]
    for line in [*labelled, *lines[:6]]:
        words = line.strip(" .:-|•").split()
        if not 2 <= len(words) <= 5 or _NOT_A_NAME.search(line):
            continue
        for alphabet in (r"[A-Za-z][A-Za-z.'-]*", "[\u0621-\u064a]+"):
            if all(re.fullmatch(alphabet, w) for w in words) and max(map(len, words)) > 2:
                return " ".join(w.capitalize() if w.isupper() or w.islower() else w for w in words)[:60]
    return None


def phone_in(text: str) -> str | None:
    if m := _PHONE.search(text):
        return "0" + re.sub(r"\D", "", m[1])
    # Arabic digits may also come backwards. When both ways look like a mobile, nobody can tell which one is it.
    for run in re.findall("[٠-٩]{11}", text):
        digits = "".join(str(unicodedata.digit(ch)) for ch in run)
        fits = [d for d in (digits, digits[::-1]) if re.fullmatch(r"01[0125]\d{8}", d)]
        if len(set(fits)) == 1:
            return fits[0]
    return None


def facts(content: bytes) -> dict:
    """{"name", "phone"}: whatever of them is there. The mobile is written 01xxxxxxxxx."""
    raw = text_of(content)
    text = re.sub("[\u200b-\u200f\u202a-\u202e\u2066-\u2069\u0640\u064b-\u0652\ufeff]", "", unicodedata.normalize("NFKC", raw))
    found = {}
    if phone := phone_in(text):
        found["phone"] = phone
    if not reversed_letters(text) and (name := name_in(text)):
        found["name"] = name
    return found


async def read_cv(bot: Bot, file_id: str) -> dict:
    """What the file says, or {}. Never in the way of the user: anything that goes wrong means the bot asks."""
    process = None
    try:
        file = await bot.get_file(file_id)
        if (file.file_size or 0) > LARGEST:
            return {}
        content = (await bot.download_file(file.file_path, timeout=20)).read()
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "jobsbot.cvread", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(process.communicate(content), SECONDS)
        return json.loads(out) if process.returncode == 0 else {}
    except Exception as e:
        log.warning("could not read a CV: %s", type(e).__name__)
        return {}
    finally:
        if process and process.returncode is None:
            process.kill()
            await process.wait()


if __name__ == "__main__":
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (600_000_000, 600_000_000))
        resource.setrlimit(resource.RLIMIT_CPU, (SECONDS, SECONDS))
    except ImportError:  # Windows without Docker
        pass
    print(json.dumps(facts(sys.stdin.buffer.read())))
