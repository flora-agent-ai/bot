"""Проверка самих уроков: формат, программа курсов и правильность ответов через настоящий luau."""

import os

import pytest

from app import game, luau, ui
from app.content import AssembleStep, ChoiceStep

LUAU = os.environ.get("LUAU_BIN", "luau")
needs_luau = pytest.mark.skipif(not luau.available(LUAU), reason="luau не установлен (brew install luau)")


def steps_of(courses, kind):
    return [(c.id, d.day, i, s) for c in courses.values() for d in c.days.values()
            for i, s in enumerate(d.steps) if isinstance(s, kind)]


def test_courses_and_order(courses):
    assert list(courses) == ["obby", "tycoon"]
    assert courses["tycoon"].requires == "obby"


def test_lessons_match_plan(courses):
    for c in courses.values():
        assert sorted(c.days) == [d.day for d in c.plan], f"{c.id}: не у всех дней программы есть урок"
        for day in c.days.values():
            plan = c.plan[day.day - 1]
            assert day.title == plan.title, f"{c.id}, день {day.day}: заголовок расходится с course.yaml"
            assert day.topics == plan.topics, f"{c.id}, день {day.day}: темы расходятся с course.yaml"


def test_every_day_builds_the_game(courses):
    for c in courses.values():
        days = {day for day, _, _ in c.project_steps()}
        assert days == set(c.days), f"{c.id}: в каждом дне должен быть кусочек игры"
        assert {s.project for _, _, s in c.project_steps()} == {f.name for f in c.game}


def test_callback_data_fits_telegram_limit(courses):
    for c in courses.values():
        for day in c.days.values():
            for idx, step in enumerate(day.steps):
                n = len(step.pieces) + len(step.extra) if isinstance(step, AssembleStep) else 6
                assert len(ui.Piece(t=c.id, day=day.day, step=idx, idx=n).pack().encode()) <= 64


@needs_luau
def test_predict_answers_are_real_output(courses):
    for track, day, idx, step in steps_of(courses, ChoiceStep):
        if not step.predict:
            continue
        where = f"{track}, день {day}, шаг {idx + 1}"
        res = luau.run(step.code, LUAU)
        assert res.ok, f"{where}: код падает: {res.error}"
        assert res.output == step.options[step.answer], (
            f"{where}: luau выводит {res.output!r}, а в ответе {step.options[step.answer]!r}")
        wrong = [o for i, o in enumerate(step.options) if i != step.answer and o == res.output]
        assert not wrong, f"{where}: неверный вариант совпадает с выводом"


@needs_luau
def test_assembled_code_runs(courses):
    for track, day, idx, step in steps_of(courses, AssembleStep):
        if step.project or step.roblox:  # без Roblox не запустить; модули проверяются отдельно
            continue
        res = luau.run("\n".join(step.pieces), LUAU)
        assert res.ok, f"{track}, день {day}, шаг {idx + 1}: собранный код падает: {res.error}"
        if step.output:
            assert res.output == step.output, f"{track}, день {day}, шаг {idx + 1}: вывод {res.output!r}"


def module_source(course, file):
    parts = {(d, i): (st.project, game.fill("\n".join(st.pieces), course.var_defaults()))
             for d, i, st in course.project_steps()}
    return game.script_sources(course, parts)[file][1]


@needs_luau
def test_rules_module_works(courses):
    """Модуль Rules (Обби) из кусочков всех дней — настоящий Luau, и правила работают как задумано."""
    body = module_source(courses["obby"], "Rules").replace("return Rules", "")
    checks = ('print(Rules.gameName, Rules.canOpenDoor(4), Rules.canOpenDoor(5), '
              'Rules.addCoins(2, 3), Rules.titleFor(0), Rules.titleFor(4), Rules.titleFor(9))')
    res = luau.run(body + "\n" + checks, LUAU)
    assert res.ok, res.error
    assert res.output == "Мой обби\tfalse\ttrue\t5\tНовичок\tИскатель\tКороль обби"


@needs_luau
def test_tycoon_module_works(courses):
    """Модуль Tycoon: поиск зданий, доход купленных и проверка покупки."""
    body = module_source(courses["tycoon"], "Tycoon").replace("return Tycoon", "")
    checks = '''
local b, i = Tycoon.find("Пекарня")
print(b.price, i, Tycoon.find("Нет такого"))
print(Tycoon.income(), Tycoon.canBuy(10, "Ларёк"), Tycoon.canBuy(9, "Ларёк"))
Tycoon.owned["Ларёк"] = true
Tycoon.owned["Пекарня"] = true
print(Tycoon.income(), Tycoon.canBuy(1000, "Ларёк"), Tycoon.canBuy(300, "Фабрика"))
'''
    res = luau.run(body + checks, LUAU)
    assert res.ok, res.error
    assert res.output == "60\t2\tnil\n0\ttrue\tfalse\n6\tfalse\ttrue"
