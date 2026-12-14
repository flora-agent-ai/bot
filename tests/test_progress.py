from datetime import date

from app import progress

TODAY = date(2026, 12, 14)


def avail(day_done, done_on, ready=(1, 2), unlock=False):
    return progress.next_lesson(day_done, done_on, TODAY, 7, set(ready), unlock)


def test_first_lesson_is_open():
    assert avail(0, None) == progress.Availability(1, "ok")


def test_next_lesson_waits_until_tomorrow():
    assert avail(1, "2026-12-14").reason == "tomorrow"
    assert avail(1, "2026-12-13") == progress.Availability(2, "ok")
    assert avail(1, "2026-12-14", unlock=True).reason == "ok"


def test_unwritten_lesson_and_finish():
    assert avail(2, "2026-12-10").reason == "not_ready"
    assert avail(7, "2026-12-10").reason == "finished"


def test_streak():
    assert progress.touch_streak(0, None, TODAY) == 1
    assert progress.touch_streak(3, "2026-12-13", TODAY) == 4
    assert progress.touch_streak(3, "2026-12-14", TODAY) == 3
    assert progress.touch_streak(5, "2026-12-11", TODAY) == 1


def test_rank():
    assert progress.rank(0) == ("🐣 Новичок", 60)
    assert progress.rank(60)[0] == "🔧 Скриптёр"
    assert progress.rank(10_000) == ("👑 Легенда Roblox", None)
