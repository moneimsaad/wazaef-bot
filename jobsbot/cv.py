"""Announces a coming feature: sending a subscriber's CV to companies. Nothing is collected yet."""
from pathlib import Path
from urllib.parse import quote

from aiogram import Bot
from aiogram.types import FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup, Message

from .screens import BLUE, GREEN, View, button, keyboard

POSTER = Path(__file__).with_name("cv.jpg")
ENOUGH = 50  # the number of people waiting is shown once it says something

HOOK = "متقدّمش تاني... إحنا هنقدّملك!"
_PITCH = (
    f"🔥 <b>قريبًا: {HOOK}</b>\n\n"
    "ارفع سيرتك الذاتية <b>مرة واحدة</b>، والباقي علينا:\n\n"
    "📄 <b>سيرتك الذاتية</b> توصل للشركات اللي بتطلب مهنتك\n"
    "💬 <b>على الواتساب والإيميل</b>، من غير ما تكتب لحد\n"
    "📅 <b>ميعاد الإنترفيو</b> ننسّقه مع الشركة ويوصلك هنا\n\n"
)
TEXT = _PITCH + (
    "👇 احجز مكانك، وهنبعتلك أول ما نشتغل.\n\n"
    "<i>لسه بنجهزها، فمتبعتش سيرتك الذاتية دلوقتي.</i>"
)
CHANNEL_TEXT = _PITCH + "👇 سجّل دلوقتي في البوت، وهنبعتلك أول ما نشتغل."


def share_url(username: str) -> str:
    link = f"https://t.me/{username}?start=cv"
    words = f"🔥 قريبًا: {HOOK}\nارفع سيرتك الذاتية مرة واحدة، وتوصل للشركات اللي بتطلب مهنتك."
    return f"https://t.me/share/url?url={quote(link, safe='')}&text={quote(words, safe='')}"


def buttons(asked: bool, username: str | None, home: bool = True) -> InlineKeyboardMarkup:
    """home=False for the announcement: its first copy is what the others are copied from, so it must stay as it is."""
    press = "cv:yes" if home else "cv:yes:card"
    notify = button("✅ مكانك محجوز، هنبلّغك", press) if asked else button("🔥 احجز مكاني", press, GREEN)
    share = [InlineKeyboardButton(text="📤 قول لصاحبك اللي بيدوّر على شغل", url=share_url(username))] if username else []
    return keyboard([notify], share, [button("🏠 الرئيسية", "home")] if home else [])


def screen(asked: bool, waiting: int, username: str | None) -> View:
    crowd = f"\n\n👥 حجزوا لحد دلوقتي: <b>{waiting}</b>" if waiting >= ENOUGH else ""
    return TEXT + crowd, buttons(asked, username)


async def send_poster(bot: Bot, chat_id: int, text: str, markup: InlineKeyboardMarkup) -> Message:
    return await bot.send_photo(chat_id, FSInputFile(POSTER), caption=text, reply_markup=markup, parse_mode="HTML")


def channel_buttons(username: str) -> InlineKeyboardMarkup:
    return keyboard([InlineKeyboardButton(text="🔥 احجز مكاني", url=f"https://t.me/{username}?start=cv", style=GREEN)])


def admin_screen(asked: int, today: int, username: str | None) -> View:
    return (
        "<b>🔥 إعلان ميزة الـ CV</b>\n\n"
        f"حجزوا مكان: <b>{asked}</b> (آخر 24 ساعة: {today})\n\n"
        f"<b>لينك الإعلان:</b>\n<code>https://t.me/{username}?start=cv</code>\n"
        "بيفتح الإعلان بالصورة على طول. وللجروبات زوّد رقم الجروب عشان تعرف مين جه منين، زي:\n"
        f"<code>https://t.me/{username}?start=cv-01</code>\n\n"
        "الرسالة والبوست هتشوفهم الأول وتأكد قبل ما يتبعتوا.",
        keyboard([button("📣 رسالة لكل المشتركين", "a:cvsend", BLUE)], [button("📢 بوست في القناة", "a:cvpost", BLUE)],
                 [button("🔄 تحديث", "a:cv"), button("🔙 الأرقام", "a:stats")]),
    )
