"""The admin's home and its sections. Every admin screen leads back here."""
from .db import Database
from .screens import BLUE, GREEN, View, button, keyboard

PANEL = button("👑 لوحة الأدمن", "a:home")
SECTIONS = {"jobs": "💼 الوظايف", "users": "👥 المشتركين", "ads": "📣 الإعلانات"}


def back_to(section: str) -> list:
    return [button(f"🔙 {SECTIONS[section]}", f"a:m:{section}"), PANEL]


async def panel_card(db: Database) -> View:
    s = await db.stats()
    waiting = [
        [button(f"💰 تحويلات للمراجعة ({s['topups']})", "a:t:next", GREEN)] if s["topups"] else [],
        [button(f"📄 طلبات CV مفتوحة ({s['orders']})", "a:o", GREEN)] if s["orders"] else [],
        [button(f"🔎 وظايف للمراجعة ({s['review']})", "a:review", GREEN)] if s["review"] else [],
    ]
    if s["to_apply"]:
        waiting.append([button(f"📨 طلبات تقديم جديدة ({s['to_apply']})", "a:ap", GREEN)])
    text = (
        "<b>👑 لوحة الأدمن</b>\n\n"
        f"👥 مشتركين نشطين: <b>{s['active']}</b> (جداد النهارده: {s['joined']})\n"
        f"💼 وظايف آخر 24 ساعة: <b>{s['published']}</b>\n\n"
        + ("<b>🔔 مستنيين منك:</b>" if any(waiting) else "✅ مفيش حاجة مستنياك دلوقتي.")
    )
    return text, keyboard(
        *waiting,
        [button(SECTIONS["jobs"], "a:m:jobs", BLUE), button(SECTIONS["users"], "a:m:users", BLUE)],
        [button("📄 طلبات الـ CV", "a:o", BLUE), button("💳 الدفع والمحفظة", "a:pay", BLUE)],
        [button("📨 التقديم للشركات", "a:ap", BLUE), button(SECTIONS["ads"], "a:m:ads", BLUE)],
        [button("📊 الأرقام", "a:stats"), button("🩺 الفحص", "a:check"), button("🔄 تحديث", "a:home")])


async def section_card(section: str, db: Database) -> View:
    s = await db.stats()
    if section == "jobs":
        about = "الوظايف بتتنشر لوحدها من القناة. من هنا تنشر وظيفة بإيدك، أو تراجع اللي البوت مش متأكد منه."
        rows = [[button("📝 انشر وظيفة", "a:new:post", GREEN)],
                [button(f"🔎 مراجعة الوظايف ({s['review']})", "a:review", BLUE if s["review"] else None)]]
    elif section == "users":
        about = f"نشطين: <b>{s['active']}</b> • وقفوا: {s['stopped']} • حظروا البوت: {s['blocked']}"
        rows = [[button("👥 كل المشتركين", "a:users:all:0", BLUE), button("🔍 ابحث عن مشترك", "a:new:find", BLUE)],
                [button("🔗 لينكات الجروبات", "a:links:0")], [button("📈 الطلب والمصادر", "a:growth")]]
    else:
        about = "كل رسالة بتشوفها الأول، ومبتتبعتش غير لما تأكد."
        rows = [[button("📣 رسالة لكل المشتركين", "a:new:cast", GREEN)], [button("📢 كارت الاشتراك في القناة", "a:invite")],
                [button("🔥 إعلان «إحنا هنقدّملك»", "a:cv")]]
    return f"<b>{SECTIONS[section]}</b>\n\n{about}", keyboard(*rows, [PANEL])
