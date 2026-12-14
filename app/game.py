"""Сборка игры ученика: его кусочки кода + готовая карта → файл .rbxlx для Roblox Studio.

.rbxlx — XML-формат места Roblox. Studio открывает его через File → Open,
а дальше игру публикуют через File → Publish to Roblox.

Карты — готовые шаблоны (у каждого курса свой, поле map в course.yaml). Имена деталей
и папок (Coins, Lava, Door, Buttons, Buildings…) используют скрипты учеников — менять их нельзя.
"""

import re
from dataclasses import dataclass, field
from xml.sax.saxutils import escape

from .content import Course

# Материалы и форма детали — числа из формата Roblox (Enum.Material, Enum.PartType)
PLASTIC, NEON, WOOD, GRASS = 256, 288, 512, 1280
BLOCK, CYLINDER = 1, 2


def sanitize_name(text: str, max_len: int = 30) -> str:
    """Название игры от ребёнка — оно встанет внутрь строки Luau, поэтому убираем всё опасное."""
    text = re.sub(r"[\"'\\\[\]\n\r\t<>&]", "", text).strip()
    text = re.sub(r"\s+", " ", text)
    return text[:max_len].strip()


def fill(code: str, vars: dict[str, str]) -> str:
    """Подставляет ответы ученика ({game_name}, {tycoon_name}…) в кусочек кода."""
    for key, value in vars.items():
        code = code.replace("{" + key + "}", value)
    return code


@dataclass
class Status:
    collected: int
    total: int
    missing_days: list[int] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return self.collected == self.total


def status(course: Course, parts: dict) -> Status:
    steps = course.project_steps()
    missing = [day for day, idx, _ in steps if (day, idx) not in parts]
    return Status(len(steps) - len(missing), len(steps), missing)


def script_sources(course: Course, parts: dict) -> dict[str, tuple[str, str]]:
    """{имя файла: (класс, исходный код)} — кусочки ученика по порядку дней, в рамке header/footer."""
    out = {}
    for f in course.game:
        chunks = [f.header.rstrip("\n")] if f.header else []
        for day, idx, step in course.project_steps():
            if step.project == f.name and (day, idx) in parts:
                chunks.append(f"-- День {day}\n" + parts[(day, idx)][1])
        if f.footer:
            chunks.append(f.footer.rstrip("\n"))
        out[f.name] = (f.cls, "\n\n".join(chunks) + "\n")
    return out


# --- карта ---

@dataclass
class Part:
    name: str
    pos: tuple[float, float, float]
    size: tuple[float, float, float]
    color: tuple[int, int, int]
    material: int = PLASTIC
    shape: int = BLOCK
    can_collide: bool = True
    cls: str = "Part"
    rotate_y90: bool = False  # монеты-цилиндры поворачиваем лицом к игроку
    transparency: float = 0


@dataclass
class Folder:
    name: str
    children: list[Part]


PLATFORM_COLORS = [(13, 105, 172), (245, 205, 48), (75, 151, 75), (196, 40, 28),
                   (107, 50, 124), (218, 133, 65), (4, 175, 236), (255, 102, 204)]
LAVA = (255, 60, 0)


def obby_map() -> list[Part | Folder]:
    """Обби вдоль оси Z: старт → 8 платформ с монетами (на двух — полоска лавы) →
    площадка с дверью-секретом и финишем; внизу — пол из лавы."""
    heights = [0.5, 1.5, 3, 3, 4.5, 6, 6, 7.5]  # центры платформ толщиной 1
    platforms, coins, lava = [], [], []
    for i, y in enumerate(heights):
        z = 12 + i * 12
        platforms.append(Part(f"Platform{i + 1}", (0, y, z), (8, 1, 8), PLATFORM_COLORS[i]))
        coins.append(Part("Coin", (0, y + 3, z), (0.4, 3, 3), (255, 215, 0), NEON, CYLINDER,
                          can_collide=False, rotate_y90=True))
        if i in (3, 6):  # полоска лавы поперёк платформы — её надо перепрыгнуть
            lava.append(Part("LavaStrip", (0, y + 0.7, z), (8, 0.4, 2), LAVA, NEON))
    lava.append(Part("LavaFloor", (0, -8, 60), (60, 1, 160), LAVA, NEON))
    end_y, end_z = 7.5, 110
    return [
        Part("SpawnLocation", (0, 0.5, 0), (12, 1, 12), (163, 162, 165), cls="SpawnLocation"),
        Folder("Platforms", platforms),
        Folder("Coins", coins),
        Folder("Lava", lava),
        Part("EndPlatform", (0, end_y, end_z), (12, 1, 12), (163, 162, 165)),
        Part("Door", (0, end_y + 5.5, end_z - 4), (12, 10, 1), (105, 64, 40), WOOD),
        Part("Finish", (0, end_y + 0.6, end_z + 2), (8, 0.2, 6), (0, 255, 0), NEON),
    ]


# Здания тайкона: (имя, размер, цвет). Имена — как в Tycoon.buildings (день 2 курса «Тайкон»).
TYCOON_BUILDINGS = [
    ("Ларёк", (6, 4, 6), (255, 170, 0)),
    ("Пекарня", (7, 6, 7), (218, 133, 65)),
    ("Фабрика", (9, 9, 9), (99, 95, 98)),
    ("Банк", (9, 12, 9), (248, 248, 248)),
    ("Ракета", (4, 22, 4), (196, 40, 28)),
]


def tycoon_map() -> list[Part | Folder]:
    """Участок 70×50: синяя площадка владельца, ряд зелёных кнопок, за ними — места под 5 зданий.
    Здания и кнопки сначала невидимы: их показывают скрипты ученика."""
    buildings, buttons = [], []
    for i, (name, size, color) in enumerate(TYCOON_BUILDINGS):
        x = -24 + i * 12
        buildings.append(Part(name, (x, 0.5 + size[1] / 2, 12), size, color,
                              can_collide=False, transparency=1))
        buttons.append(Part(name, (x, 0.7, -2), (5, 0.4, 5), (0, 255, 0), NEON, transparency=1))
    return [
        Part("SpawnLocation", (0, 0.5, -30), (12, 1, 12), (163, 162, 165), cls="SpawnLocation"),
        Part("Plot", (0, 0, 0), (70, 1, 50), (75, 151, 75), GRASS),
        Part("ClaimPad", (0, 0.7, -16), (8, 0.4, 8), (13, 105, 172), NEON),
        Folder("Buildings", buildings),
        Folder("Buttons", buttons),
    ]


MAPS = {"obby": obby_map, "tycoon": tycoon_map}


# --- XML ---

class _Writer:
    def __init__(self):
        self.lines: list[str] = []
        self.ref = 0

    def item(self, cls: str, props: list[str], children=()) -> None:
        self.ref += 1
        self.lines.append(f'<Item class="{cls}" referent="RBX{self.ref:032X}">')
        self.lines.append("<Properties>" + "".join(props) + "</Properties>")
        for child in children:
            child()
        self.lines.append("</Item>")


def _name(n: str) -> str:
    return f'<string name="Name">{escape(n)}</string>'


def _part_props(p: Part) -> list[str]:
    x, y, z = p.pos
    rot = "0 0 1 0 1 0 -1 0 0" if p.rotate_y90 else "1 0 0 0 1 0 0 0 1"
    r = rot.split()
    cframe = (f'<CoordinateFrame name="CFrame"><X>{x}</X><Y>{y}</Y><Z>{z}</Z>'
              + "".join(f"<R{i // 3}{i % 3}>{v}</R{i // 3}{i % 3}>" for i, v in enumerate(r))
              + "</CoordinateFrame>")
    sx, sy, sz = p.size
    rgb = p.color
    color = 0xFF000000 | (rgb[0] << 16) | (rgb[1] << 8) | rgb[2]
    return [
        _name(p.name),
        '<bool name="Anchored">true</bool>',
        f'<bool name="CanCollide">{"true" if p.can_collide else "false"}</bool>',
        cframe,
        f'<Vector3 name="size"><X>{sx}</X><Y>{sy}</Y><Z>{sz}</Z></Vector3>',
        f'<Color3uint8 name="Color3uint8">{color}</Color3uint8>',
        f'<token name="Material">{p.material}</token>',
        f'<token name="shape">{p.shape}</token>',
        f'<float name="Transparency">{p.transparency}</float>',
    ]


def build_place(sources: dict[str, tuple[str, str]], map_name: str = "obby") -> str:
    w = _Writer()

    def emit(node):
        def go():
            if isinstance(node, Folder):
                w.item("Folder", [_name(node.name)], [emit(c) for c in node.children])
            else:
                w.item(node.cls, _part_props(node))
        return go

    def script(name, cls, source):
        def go():
            w.item(cls, [_name(name), f'<ProtectedString name="Source">{escape(source)}</ProtectedString>'])
        return go

    w.lines.append('<roblox xmlns:xmime="http://www.w3.org/2005/05/xmlmime" '
                   'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
                   'xsi:noNamespaceSchemaLocation="http://www.roblox.com/roblox.xsd" version="4">')
    w.item("Workspace", [_name("Workspace")], [emit(n) for n in MAPS[map_name]()])
    w.item("ServerScriptService", [_name("ServerScriptService")],
           [script(name, cls, src) for name, (cls, src) in sources.items()])
    w.lines.append("</roblox>")
    return "\n".join(w.lines) + "\n"
