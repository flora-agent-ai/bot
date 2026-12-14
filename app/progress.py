"""Правила курса без Telegram: когда открывается день, серия дней, опыт и звания."""

from dataclasses import dataclass
from datetime import date, timedelta

XP_FIRST_TRY = 10
XP_SECOND_TRY = 5
XP_LATER = 2
XP_DAY_BONUS = 20
XP_QUIZ = 3

RANKS = [  # (с какого опыта, звание)
    (0, "🐣 Новичок"),
    (60, "🔧 Скриптёр"),
    (150, "⚙️ Механик"),
    (300, "🧠 Кодер"),
    (500, "🚀 Разработчик"),
    (800, "👑 Легенда Roblox"),
]


@dataclass
class Availability:
    day: int | None  # какой урок можно проходить сейчас (None — ничего)
    reason: str  # "ok", "tomorrow" (сегодня уже был урок), "not_ready" (урок ещё не написан), "finished"


def next_lesson(day_done: int, day_done_on: str | None, today: date, total_days: int,
                ready_days: set[int], unlock_all: bool = False) -> Availability:
    """Следующий урок открывается на следующий календарный день после предыдущего.

    Так у ребёнка появляется привычка «урок в день», а курс не проглатывается за вечер.
    """
    nxt = day_done + 1
    if nxt > total_days:
        return Availability(None, "finished")
    if day_done and day_done_on == today.isoformat() and not unlock_all:
        return Availability(nxt, "tomorrow")
    if nxt not in ready_days:
        return Availability(nxt, "not_ready")
    return Availability(nxt, "ok")


def touch_streak(streak: int, last_active: str | None, today: date) -> int:
    """Серия растёт, если ученик был активен вчера, и сбрасывается после пропуска."""
    if last_active == today.isoformat():
        return max(streak, 1)
    if last_active == (today - timedelta(days=1)).isoformat():
        return streak + 1
    return 1


def xp_for_attempt(attempts_before: int) -> int:
    return {0: XP_FIRST_TRY, 1: XP_SECOND_TRY}.get(attempts_before, XP_LATER)


def rank(xp: int) -> tuple[str, int | None]:
    """Звание и сколько опыта до следующего (None — максимальное)."""
    current = RANKS[0][1]
    for need, name in RANKS:
        if xp >= need:
            current = name
        else:
            return current, need - xp
    return current, None
