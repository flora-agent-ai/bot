"""Уроки курса: читаются из content/*.yaml и проверяются при загрузке.

Типы шагов:
  doc      — карточка «документации»: объяснение и пример кода
  fact     — интересный факт
  choice   — вопрос с вариантами-кнопками (в т.ч. «что выведет код» и «найди ошибку»)
  poll     — встроенная викторина Telegram (только текст, без кода)
  assemble — «собери код из кусочков» кнопками; с project: — это кусочек игры ученика
  ask      — ученик пишет ответ текстом (например, название своей игры)
"""

from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator


class DocStep(BaseModel):
    type: Literal["doc"]
    title: str = ""
    text: str
    code: str = ""


class FactStep(BaseModel):
    type: Literal["fact"]
    text: str
    code: str = ""


class ChoiceStep(BaseModel):
    type: Literal["choice"]
    question: str
    code: str = ""
    numbered: bool = False  # показать номера строк (для «найди ошибку»)
    options: list[str] = Field(min_length=2, max_length=6)
    answer: int
    explain: str = ""
    hint: str = ""
    # True — правильный ответ равен выводу кода; тесты сверяют его с настоящим luau
    predict: bool = False

    @model_validator(mode="after")
    def _check(self):
        if not 0 <= self.answer < len(self.options):
            raise ValueError(f"answer={self.answer} вне вариантов")
        if self.predict and not self.code:
            raise ValueError("predict: true без code")
        return self


class PollStep(BaseModel):
    type: Literal["poll"]
    question: str = Field(max_length=300)
    options: list[str] = Field(min_length=2, max_length=10)
    answer: int
    explain: str = Field(default="", max_length=200)

    @model_validator(mode="after")
    def _check(self):
        if not 0 <= self.answer < len(self.options):
            raise ValueError(f"answer={self.answer} вне вариантов")
        if any(len(o) > 100 for o in self.options):
            raise ValueError("вариант викторины длиннее 100 символов")
        return self


class AssembleStep(BaseModel):
    type: Literal["assemble"]
    task: str
    # Кусочки кода в правильном порядке; кусочек может быть из нескольких строк.
    # {game_name} заменяется на название игры ученика.
    pieces: list[str] = Field(min_length=2)
    extra: list[str] = []  # лишние кусочки-ловушки
    output: str = ""  # что выведет собранный код (сверяется с luau в тестах)
    explain: str = ""
    hint: str = ""
    project: str = ""  # в какой файл игры ученика сохранить собранный код (game.files в course.yaml)
    roblox: bool = False  # код использует Roblox (game, workspace…): вне Roblox его не запустить

    @field_validator("pieces", "extra")
    @classmethod
    def _strip(cls, v: list[str]) -> list[str]:
        return [p.rstrip("\n") for p in v]

    @model_validator(mode="after")
    def _check(self):
        labels = [piece_label(p) for p in self.pieces + self.extra]
        if len(set(labels)) != len(labels):
            raise ValueError("у кусочков одинаковые первые строки — на кнопках их не различить")
        return self


class AskStep(BaseModel):
    type: Literal["ask"]
    key: str  # под каким именем сохранить ответ (например, game_name)
    question: str
    default: str
    max_len: int = 30
    explain: str = ""


Step = Annotated[DocStep | FactStep | ChoiceStep | PollStep | AssembleStep | AskStep,
                 Field(discriminator="type")]
INTERACTIVE = (ChoiceStep, PollStep, AssembleStep, AskStep)


def piece_label(piece: str) -> str:
    """Подпись кнопки: первая строка кусочка (и «…», если строк больше)."""
    lines = piece.strip("\n").split("\n")
    return lines[0].strip() + (" …" if len(lines) > 1 else "")


class Day(BaseModel):
    day: int
    title: str
    goal: str  # что ребёнок сделает в своём проекте сегодня
    topics: list[str]  # темы дня: по ним DeepSeek составляет вопросы квиза
    steps: list[Step] = Field(min_length=1)


class PlanDay(BaseModel):
    day: int
    title: str
    goal: str
    topics: list[str]


class GameFile(BaseModel):
    """Скрипт в игре ученика. Собирается из кусочков project-шагов по порядку дней."""
    name: str
    cls: Literal["Script", "ModuleScript"] = Field(alias="class")
    header: str = ""  # готовая рамка до кусочков ученика
    footer: str = ""  # и после них


class Course(BaseModel):
    id: str = ""  # имя папки курса: obby, tycoon
    order: int = 0
    emoji: str = "🎮"
    title: str
    about: str = ""
    requires: str = ""  # курс, который нужно пройти до этого
    map: str = "obby"  # шаблон карты для игры ученика (app/game.py)
    name_var: str = "game_name"  # ответ ученика с названием игры
    project: str
    plan: list[PlanDay]  # программа всех дней (даже тех, у которых ещё нет урока)
    game: list[GameFile] = []
    days: dict[int, Day] = {}

    @property
    def total_days(self) -> int:
        return len(self.plan)

    def topics_up_to(self, day: int) -> list[str]:
        """Все темы, пройденные к концу дня `day` — квиз не спрашивает дальше них."""
        return [t for d in self.plan if d.day <= day for t in d.topics]

    def project_steps(self) -> list[tuple[int, int, AssembleStep]]:
        """Все шаги, которые собирают игру: (день, номер шага, шаг)."""
        return [(d.day, i, s) for d in sorted(self.days.values(), key=lambda d: d.day)
                for i, s in enumerate(d.steps) if isinstance(s, AssembleStep) and s.project]

    def var_defaults(self) -> dict[str, str]:
        """Ответы по умолчанию для шагов ask: если ученик промолчал."""
        return {s.key: s.default for d in self.days.values() for s in d.steps if isinstance(s, AskStep)}


def load_course(course_dir: Path) -> Course:
    raw = yaml.safe_load((course_dir / "course.yaml").read_text(encoding="utf-8"))
    course = Course(id=course_dir.name, **raw)
    for path in sorted(course_dir.glob("day*.yaml")):
        day = Day(**yaml.safe_load(path.read_text(encoding="utf-8")))
        if day.day in course.days:
            raise ValueError(f"{course.id}/{path.name}: день {day.day} уже описан в другом файле")
        course.days[day.day] = day
    files = {f.name for f in course.game}
    for day, idx, step in course.project_steps():
        if step.project not in files:
            raise ValueError(f"{course.id}, день {day}, шаг {idx + 1}: файла {step.project!r} нет в game")
    return course


def load_courses(content_dir: Path) -> dict[str, Course]:
    """Все курсы из content/<курс>/course.yaml, по порядку order."""
    courses = [load_course(p.parent) for p in sorted(content_dir.glob("*/course.yaml"))]
    by_id = {c.id: c for c in sorted(courses, key=lambda c: c.order)}
    for c in by_id.values():
        if c.requires and c.requires not in by_id:
            raise ValueError(f"курс {c.id}: requires={c.requires!r}, а такого курса нет")
    return by_id


# --- статьи «Почитать» ---

class Page(BaseModel):
    text: str
    code: str = ""


class Article(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9_]{1,20}$")
    order: int = 0
    emoji: str = "📄"
    title: str
    teaser: str = ""  # анонс для поста; пусто — первый абзац статьи
    cover: str = ""   # картинка-обложка; пусто — covers/<id>.png, если такой файл есть
    pages: list[Page] = Field(min_length=1)

    def lead(self) -> str:
        return self.teaser.strip() or self.pages[0].text.strip().split("\n\n")[0]

    def minutes(self) -> int:
        """Время чтения: дети читают примерно 120 слов в минуту."""
        words = sum(len((p.text + " " + p.code).split()) for p in self.pages)
        return max(1, round(words / 120))


def load_articles(content_dir: Path) -> list[Article]:
    arts = [Article(**yaml.safe_load(p.read_text(encoding="utf-8")))
            for p in sorted((content_dir / "articles").glob("*.yaml"))]
    ids = [a.id for a in arts]
    if len(set(ids)) != len(ids):
        raise ValueError("у статей повторяются id")
    folder = content_dir / "articles"
    for a in arts:  # путь к обложке — полный, чтобы бот нашёл её из любой папки
        cover = folder / (a.cover or f"covers/{a.id}.png")
        if a.cover and not cover.exists():
            raise ValueError(f"статья {a.id}: нет картинки {cover}")
        a.cover = str(cover.resolve()) if cover.exists() else ""
    return sorted(arts, key=lambda a: a.order)
