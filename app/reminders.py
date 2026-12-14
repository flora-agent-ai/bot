"""Ежедневное напоминание об уроке в выбранный учеником час."""

import asyncio
import logging
from datetime import datetime

from aiogram import Bot
from aiogram.exceptions import TelegramForbiddenError

from .bot import AppContext, menu_kb

log = logging.getLogger(__name__)


def reminder_text(ctx: AppContext, user) -> str | None:
    """Текст напоминания о текущем курсе или None, если напоминать сейчас не о чем."""
    course, prog = ctx.active(user)
    if prog.cur_day:
        return f"👀 Урок {prog.cur_day} ждёт — ты остановился на середине. Доделаем?"
    av = ctx.availability(prog)
    if av.reason != "ok":
        return None
    plan = course.plan[av.day - 1]
    streak = f"\nНе теряй серию: 🔥 {user.streak} дн. подряд!" if user.streak >= 2 else ""
    return f"🎮 Урок {av.day} открыт: <b>{plan.title}</b>\nСегодня: {plan.goal}.{streak}"


async def tick(bot: Bot, ctx: AppContext) -> None:
    now = datetime.now(ctx.settings.tz)
    today = now.date().isoformat()
    for user in ctx.db.all_users():
        if not ctx.is_allowed(user.id, user.username):  # доступ закрыли — не беспокоим
            continue
        if user.remind_hour < 0 or now.hour < user.remind_hour:
            continue
        if user.reminded_on == today or user.last_active == today:
            continue
        text = reminder_text(ctx, user)
        if not text:
            continue
        try:
            await bot.send_message(user.id, text, reply_markup=menu_kb(ctx, user))
        except TelegramForbiddenError:
            ctx.db.update_user(user.id, blocked=1)
            continue
        ctx.db.update_user(user.id, reminded_on=today)


async def run(bot: Bot, ctx: AppContext) -> None:
    while True:
        try:
            await tick(bot, ctx)
        except Exception:
            log.exception("Ошибка в напоминаниях")
        await asyncio.sleep(60)
