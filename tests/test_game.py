"""Сборка игры: файл .rbxlx корректный, а скрипты ученика ссылаются только на то, что есть на карте."""

import re
import xml.etree.ElementTree as ET

import pytest

from app import game


def all_parts(course, vars=None):
    vars = {**course.var_defaults(), **(vars or {})}
    return {(d, i): (s.project, game.fill("\n".join(s.pieces), vars)) for d, i, s in course.project_steps()}


def children(item):
    return {c.find("Properties/string[@name='Name']").text: c for c in item.findall("Item")}


def parse(course):
    xml = game.build_place(game.script_sources(course, all_parts(course)), course.map)
    root = ET.fromstring(xml)
    services = {i.get("class"): i for i in root.findall("Item")}
    return root, children(services["Workspace"]), children(services["ServerScriptService"])


def test_status(course):
    assert not game.status(course, {}).complete
    st = game.status(course, all_parts(course))
    assert st.complete and st.collected == st.total == 7


def test_sources_in_order_with_frame(course):
    src = game.script_sources(course, all_parts(course, {"game_name": "Обби Робо"}))
    cls, rules = src["Rules"]
    assert cls == "ModuleScript"
    assert rules.startswith("-- Правила твоей игры") and rules.rstrip().endswith("return Rules")
    order = [rules.index(f"-- День {d}") for d in range(1, 6)]
    assert order == sorted(order)
    assert 'Rules.gameName = "Обби Робо"' in rules
    assert src["Coins"][0] == "Script" and "leaderstats" in src["Coins"][1]


@pytest.mark.parametrize("track", ["obby", "tycoon"])
def test_place_xml(courses, track):
    course = courses[track]
    root, world, scripts = parse(course)
    assert root.tag == "roblox" and root.get("version") == "4"
    assert set(scripts) == {f.name for f in course.game}
    assert world["SpawnLocation"].get("class") == "SpawnLocation"
    # Код восстановился из XML без потерь (кавычки, < и & экранированы)
    sources = game.script_sources(course, all_parts(course))
    for name, item in scripts.items():
        assert item.find("Properties/ProtectedString").text == sources[name][1]
    # Каждое workspace.X в скриптах существует на карте
    used = set()
    for s in sources.values():
        used |= set(re.findall(r"workspace\.(\w+)", s[1]))
    assert used and used <= set(world), used - set(world)
    refs = [i.get("referent") for i in root.iter("Item")]
    assert len(refs) == len(set(refs))


def test_obby_map(courses):
    _, world, _ = parse(courses["obby"])
    assert len(world["Coins"].findall("Item")) == 8


def test_tycoon_map_matches_buildings(courses):
    """Здания и кнопки на карте называются ровно как в Tycoon.buildings, и все сначала спрятаны."""
    course = courses["tycoon"]
    _, world, _ = parse(course)
    module = game.script_sources(course, all_parts(course))["Tycoon"][1]
    names = re.findall(r'\{ name = "([^"]+)"', module)
    assert names == ["Ларёк", "Пекарня", "Фабрика", "Банк", "Ракета"]
    assert list(children(world["Buildings"])) == names
    assert list(children(world["Buttons"])) == names
    for folder in ("Buildings", "Buttons"):
        for item in world[folder].findall("Item"):
            assert item.find("Properties/float[@name='Transparency']").text == "1"
    assert "ClaimPad" in world


def test_sanitize_name():
    assert game.sanitize_name('Мой "супер" обби\\]]') == "Мой супер обби"
    assert game.sanitize_name("  a   b  ") == "a b"
    assert len(game.sanitize_name("я" * 100)) == 30
    assert game.sanitize_name('""') == ""
