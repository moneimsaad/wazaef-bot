"""Announces a coming feature: sending a subscriber's CV to companies. Nothing is collected yet."""
from aiogram.types import InlineKeyboardMarkup

from .screens import BLUE, GREEN, View, button, keyboard

TEXT = (
    "🚀 <b>قريبًا: الـ CV بتاعك يوصل للشركات من هنا</b>\n\n"
    "1️⃣ ترفع الـ CV مرة واحدة وتحدد مهنتك.\n"
    "2️⃣ نبعته للشركات اللي بتطلب مهنتك، على الواتساب والإيميل.\n"
    "3️⃣ ننسّق معاهم ميعاد الإنترفيو، ونبلّغك بيه هنا.\n\n"
    "دوس «بلّغني» وهنبعتلك أول ما الميزة تشتغل 👇\n\n"
    "<i>لسه بنجهزها، فمتبعتش الـ CV دلوقتي.</i>"
)


def buttons(asked: bool, home: bool = True) -> InlineKeyboardMarkup:
    """home=False for the announcement: its first copy is what the others are copied from, so it must stay as it is."""
    press = "cv:yes" if home else "cv:yes:card"
    notify = button("✅ هنبلّغك أول ما تشتغل", press) if asked else button("🔔 بلّغني لما تشتغل", press, GREEN)
    return keyboard([notify], [button("🏠 الرئيسية", "home")] if home else [])


def screen(asked: bool) -> View:
    return TEXT, buttons(asked)


def admin_screen(asked: int, today: int) -> View:
    return (
        "<b>🚀 إعلان ميزة الـ CV</b>\n\n"
        "المشتركين شايفينه في القائمة الرئيسية وفي «تقديماتي».\n\n"
        f"طلبوا نبلّغهم: <b>{asked}</b>\n"
        f"منهم آخر 24 ساعة: {today}\n\n"
        "عايز توصّله لكل المشتركين في رسالة؟ هتشوفها الأول وتأكد.",
        keyboard([button("📣 جهّز رسالة للكل", "a:cvsend", BLUE)],
                 [button("🔄 تحديث", "a:cv"), button("🔙 الأرقام", "a:stats")]),
    )
