"""The guided setup of a new account: five steps, then a review and the start button.

It reuses the ordinary screens and only changes what is around them: a progress
line on top, and next/previous in place of the usual way out.
"""
import re

from . import screens as ui
from .config import Settings
from .db import Database
from .taxonomy import Taxonomy

STEPS = {1: "🎯 التخصص", 2: "📍 المحافظة", 3: "📈 الخبرة", 4: "🕒 نوع الشغل", 5: "🔔 الإشعارات"}
REVIEW, EDITING = 6, 10
# The step each menu action belongs to.
STEP_OF = {"sec": 1, "s": 1, "d": 1, "t": 1, "w": 1, "pl": 2, "exp": 3, "work": 4, "gen": 5, "quiet": 5}
NEED_TOPIC = "اختار تخصص واحد على الأقل الأول 🎯"
_WAYS_OUT = {"home", "done", "mine"}
_INNER_STEP = re.compile(r"الخطوة \d من 3: ")


def in_step(state: int | None, action: str) -> bool:
    """Is this press part of the step the user is on?"""
    return state is not None and state > 0 and STEP_OF.get(action) == state % EDITING


def wrap(view: ui.View, state: int, has_topics: bool) -> ui.View:
    text, markup = view
    step = state % EDITING
    rows = [[b for b in row if b.callback_data not in _WAYS_OUT] for row in markup.inline_keyboard]
    if state > EDITING:
        header = f"<b>✏️ تعديل: {STEPS[step]}</b>"
        rows.append([ui.button("👍 حفظ ورجوع للمراجعة", f"setup:to:{REVIEW}", ui.BLUE)] if has_topics else [])
    else:
        header = f"<b>⚡ تفعيل حسابك</b>\n{'🟢' * step}{'⚪' * (len(STEPS) - step)} الخطوة {step} من {len(STEPS)}"
        following = STEPS[step + 1].split(" ", 1)[1] if step < len(STEPS) else "المراجعة"
        if has_topics:
            rows.append([ui.button(f"التالي: {following} ›", f"setup:to:{step + 1}", ui.BLUE)])
        previous = [ui.button("🔙 السابق", f"setup:to:{step - 1}")] if step > 1 else []
        rows.append([*previous, ui.button("⏰ أكمل بعدين", "setup:later")])
    return f"{header}\n\n{_INNER_STEP.sub('', text)}", ui.keyboard(*rows)


async def review(user_id: int, db: Database, taxonomy: Taxonomy) -> ui.View:
    user, topics = await db.user(user_id), await db.topics(user_id)
    passing, _ = await db.work_effect(user_id)
    text = (
        f"<b>⚡ تفعيل حسابك</b>\n{'🟢' * len(STEPS)} آخر حاجة: راجع اختياراتك\n\n"
        f"<b>🎯 التخصص</b>\n{ui.summary(topics, taxonomy)}\n\n"
        f"<b>📍 المحافظة:</b> {ui.place_names(user['places'])}\n"
        f"<b>📈 الخبرة:</b> {ui.experience_name(user) or 'مش محددة'}\n"
        f"<b>🕒 نوع الشغل:</b> {ui.work_names(user) or 'أي نوع'}\n"
        f"<b>🌙 ساعات الهدوء:</b> {'شغالة' if user['quiet'] else 'مقفولة'}\n"
        f"<b>📢 الإعلانات العامة:</b> {'شغالة' if user['include_general'] else 'مقفولة'}"
    )
    if passing:
        text += f"\n\n📊 نزل {ui.jobs_count(passing)} تناسب الاختيارات دي آخر 7 أيام."
    return text, ui.keyboard(
        [ui.button("🚀 فعّل البوت", "setup:done", ui.GREEN)],
        *ui.grid([ui.button(f"{name}", f"setup:edit:{n}") for n, name in STEPS.items()]),
        [ui.button("⏰ أكمل بعدين", "setup:later")],
    )


async def step_view(user_id: int, state: int, db: Database, taxonomy: Taxonomy) -> ui.View:
    if state == REVIEW:
        return await review(user_id, db, taxonomy)
    step = state % EDITING
    if step == 1:
        view = await ui.sectors_screen(user_id, db, taxonomy)
    else:
        screen = {2: ui.places_screen, 3: ui.experience_screen, 4: ui.work_screen, 5: ui.alerts_screen}[step]
        view = await screen(user_id, db)
    return wrap(view, state, bool(await db.topics(user_id)))


async def move(user_id: int, state: int, db: Database, taxonomy: Taxonomy) -> tuple[ui.View, str | None]:
    """Go to a step. Nothing past the first one opens without a specialty."""
    note = None
    if state % EDITING != 1 and not await db.topics(user_id):
        state, note = 1, NEED_TOPIC
    await db.set_setup(user_id, state)
    return await step_view(user_id, state, db, taxonomy), note


async def press(
    user_id: int, name: str, arg: str, db: Database, settings: Settings, taxonomy: Taxonomy
) -> tuple[ui.View, str | None]:
    """The setup's own buttons. Each names the step it leads to, so a double tap cannot skip one."""
    state = (await db.user(user_id))["setup"]
    if not arg:  # start, or go on from where it stopped
        return await move(user_id, abs(state) if state else 1, db, taxonomy)
    action, _, number = arg.partition(":")
    if state is not None:  # else: an old message of a finished setup
        if action == "to" and number in map(str, range(1, REVIEW + 1)):
            return await move(user_id, int(number), db, taxonomy)
        if action == "edit" and number in map(str, STEPS):
            return await move(user_id, EDITING + int(number), db, taxonomy)
        if action == "later":
            await db.set_setup(user_id, -abs(state))
            return await ui.home(user_id, name, db, taxonomy), "تمام، تقدر تكمل في أي وقت من الرئيسية"
        if action == "done":
            if not await db.topics(user_id):
                return await move(user_id, 1, db, taxonomy)
            await db.set_setup(user_id, None)
            await db.activate(user_id)
            view = await ui.done_screen(user_id, db, settings, taxonomy, "🎉 حسابك اتفعّل")
            return view, "🎉 حسابك اتفعّل"
    return await ui.home(user_id, name, db, taxonomy), None
