"""Как выглядят шаги урока, меню и статьи в Telegram: тексты и кнопки."""

import html
import random
import re

from aiogram.filters.callback_data import CallbackData
from aiogram.types import (InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, KeyboardButtonRequestUsers,
                           LinkPreviewOptions, ReplyKeyboardMarkup)
from aiogram.utils.keyboard import InlineKeyboardBuilder

from .content import Article, AskStep, AssembleStep, ChoiceStep, Course, DocStep, FactStep, piece_label
from .db import Question
from .game import fill

PRAISE = ["Супер! 🎉", "Верно! 💪", "Точно! 🔥", "Красава! ⭐", "Так держать! 🚀", "В яблочко! 🎯"]


# --- данные кнопок (t — курс: obby, tycoon) ---

class Menu(CallbackData, prefix="m"):
    action: str  # lesson, quiz, game, code, download, courses, read, progress, time, home


class Track(CallbackData, prefix="t"):
    """Выбрать курс."""
    t: str


class Done(CallbackData, prefix="d"):
    """«Дальше»: шаг (day, step) курса t закончен."""
    t: str
    day: int
    step: int


class Answer(CallbackData, prefix="a"):
    t: str
    day: int
    step: int
    opt: int


class Piece(CallbackData, prefix="p"):
    """Кусочек в задании «собери код»; idx = -1 — начать заново."""
    t: str
    day: int
    step: int
    idx: int


class Skip(CallbackData, prefix="s"):
    """Оставить ответ по умолчанию в шаге ask."""
    t: str
    day: int
    step: int


class QuizAnswer(CallbackData, prefix="q"):
    qid: int
    opt: int


class RemindAt(CallbackData, prefix="r"):
    hour: int  # -1 — не напоминать


class Replay(CallbackData, prefix="rp"):
    """Повторить пройденный урок day курса t."""
    t: str
    day: int


class AdminUser(CallbackData, prefix="au"):
    """Администратор: карточка ученика uid."""
    uid: int


class AccessSet(CallbackData, prefix="ac"):
    """Администратор: открыть (on) или закрыть доступ ученику uid."""
    uid: int
    on: bool


class Read(CallbackData, prefix="rd"):
    """Статья: page 0 — пост с кнопкой «Читать», 1…N — страницы в боте; пустой id — список статей."""
    a: str
    page: int = 0


# --- текст ---

def md(text: str) -> str:
    """Мини-разметка уроков в HTML Telegram: `код` и **жирный**, всё остальное экранируется."""
    s = html.escape(text.strip())
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
    return s


def code_block(code: str, numbered: bool = False) -> str:
    lines = code.rstrip("\n").split("\n")
    if numbered:
        lines = [f"{i} │ {line}" for i, line in enumerate(lines, 1)]
    return f'<pre><code class="language-lua">{html.escape(chr(10).join(lines))}</code></pre>'


def assemble_order(step: AssembleStep, track: str, day: int, idx: int) -> list[str]:
    """Кусочки в перемешанном, но всегда одинаковом для этого шага порядке."""
    items = step.pieces + step.extra
    rnd = random.Random(f"{track}:{day}:{idx}")
    while True:
        order = items[:]
        rnd.shuffle(order)
        if order[:len(step.pieces)] != step.pieces:  # не показываем сразу готовый ответ
            return order


# --- шаги урока ---

def header(course: Course, day: int, idx: int, total: int) -> str:
    return f"<i>{course.emoji} День {day} · шаг {idx + 1}/{total}</i>\n\n"


def next_button(track: str, day: int, idx: int, last: bool) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="🏁 Завершить день" if last else "Дальше ▶️", callback_data=Done(t=track, day=day, step=idx))
    return kb.as_markup()


def render_info(course: Course, step: DocStep | FactStep, day: int, idx: int,
                total: int) -> tuple[str, InlineKeyboardMarkup]:
    if isinstance(step, FactStep):
        text = "🤯 <b>Интересный факт</b>\n\n" + md(step.text)
    else:
        text = (f"<b>{html.escape(step.title)}</b>\n\n" if step.title else "") + md(step.text)
    if step.code:
        text += "\n\n" + code_block(step.code)
    return header(course, day, idx, total) + text, next_button(course.id, day, idx, idx + 1 == total)


def render_choice(course: Course, step: ChoiceStep, day: int, idx: int,
                  total: int) -> tuple[str, InlineKeyboardMarkup]:
    text = f"❓ <b>{md(step.question)}</b>"
    if step.code:
        text += "\n\n" + code_block(step.code, step.numbered)
    kb = InlineKeyboardBuilder()
    for i, opt in enumerate(step.options):
        kb.button(text=opt, callback_data=Answer(t=course.id, day=day, step=idx, opt=i))
    kb.adjust(1)
    return header(course, day, idx, total) + text, kb.as_markup()


def render_assemble(course: Course, step: AssembleStep, day: int, idx: int, total: int, picked: list[int],
                    note: str = "", vars: dict | None = None) -> tuple[str, InlineKeyboardMarkup]:
    order = [fill(p, vars or {}) for p in assemble_order(step, course.id, day, idx)]
    text = md(step.task)
    built = "\n".join(order[i] for i in picked) or "-- пока пусто, нажимай кусочки ⬇️"
    text += "\n\n<b>Твой код:</b>\n" + code_block(built)
    if note:
        text += "\n" + note
    kb = InlineKeyboardBuilder()
    for i, piece in enumerate(order):
        if i not in picked:
            kb.button(text=piece_label(piece), callback_data=Piece(t=course.id, day=day, step=idx, idx=i))
    if picked:
        kb.button(text="↩️ Начать заново", callback_data=Piece(t=course.id, day=day, step=idx, idx=-1))
    kb.adjust(1)
    return header(course, day, idx, total) + text, kb.as_markup()


def render_ask(course: Course, step: AskStep, day: int, idx: int, total: int) -> tuple[str, InlineKeyboardMarkup]:
    kb = InlineKeyboardBuilder()
    kb.button(text=f"Оставить «{step.default}»", callback_data=Skip(t=course.id, day=day, step=idx))
    return header(course, day, idx, total) + md(step.question), kb.as_markup()


# --- квиз ---

def render_quiz(q: Question, combo: int, course: Course) -> tuple[str, InlineKeyboardMarkup]:
    text = (f"🎲 <b>Бесконечный квиз</b> · {course.emoji}"
            + (f" · комбо 🔥{combo}" if combo >= 2 else "") + "\n\n")
    text += f"❓ <b>{md(q.question)}</b>"
    if q.code:
        text += "\n\n" + code_block(q.code, q.numbered)
    kb = InlineKeyboardBuilder()
    for i, opt in enumerate(q.options):
        kb.button(text=opt, callback_data=QuizAnswer(qid=q.id, opt=i))
    kb.button(text="🏠 Меню", callback_data=Menu(action="home"))
    kb.adjust(1)
    return text, kb.as_markup()


def quiz_next_kb() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="Следующий вопрос ➡️", callback_data=Menu(action="quiz"))
    kb.button(text="🏠 Меню", callback_data=Menu(action="home"))
    kb.adjust(1)
    return kb.as_markup()


# --- меню ---

def _btn(text: str, cb: CallbackData) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=cb.pack())


def main_menu(lesson_label: str | None, started: bool, admin: bool = False) -> InlineKeyboardMarkup:
    """started — в текущем курсе пройден хотя бы один день: открыты квиз, повтор уроков и «Моя игра»."""
    rows = []
    if lesson_label:
        rows.append([_btn(lesson_label, Menu(action="lesson"))])
    if started:
        rows.append([_btn("🎲 Квиз", Menu(action="quiz")), _btn("🔁 Повторить урок", Menu(action="replay"))])
        rows.append([_btn("🧰 Моя игра", Menu(action="game")), _btn("🗺 Курсы", Menu(action="courses"))])
        rows.append([_btn("📚 Почитать", Read(a="")), _btn("🏆 Прогресс", Menu(action="progress"))])
        rows.append([_btn("⏰ Напоминания", Menu(action="time"))])
    else:
        rows.append([_btn("🗺 Курсы", Menu(action="courses")), _btn("📚 Почитать", Read(a=""))])
        rows.append([_btn("🏆 Прогресс", Menu(action="progress")), _btn("⏰ Напоминания", Menu(action="time"))])
    if admin:
        rows[-1].append(_btn("👑 Ученики", Menu(action="admin")))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def replay_kb(course: Course, day_done: int) -> InlineKeyboardMarkup:
    rows = [[_btn(f"{d}. {course.plan[d - 1].title}", Replay(t=course.id, day=d))]
            for d in range(1, day_done + 1) if d in course.days]
    rows.append([_btn("🏠 Меню", Menu(action="home"))])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_kb(users: list[tuple[int, str]]) -> InlineKeyboardMarkup:
    """Кнопка на каждого ученика — по две в ряд."""
    buttons = [_btn(label, AdminUser(uid=uid)) for uid, label in users]
    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    rows.append([_btn("➕ Добавить ученика", Menu(action="add"))])
    rows.append([_btn("🔄 Обновить", Menu(action="admin")), _btn("🏠 Меню", Menu(action="home"))])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_user_kb(uid: int, allowed: bool | None) -> InlineKeyboardMarkup:
    """allowed=None — у администратора доступ не переключается."""
    rows = []
    if allowed is True:
        rows.append([_btn("🔒 Закрыть доступ", AccessSet(uid=uid, on=False))])
    elif allowed is False:
        rows.append([_btn("✅ Открыть доступ", AccessSet(uid=uid, on=True))])
    rows.append([_btn("🔄 Обновить", AdminUser(uid=uid)), _btn("◀️ Все ученики", Menu(action="admin"))])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def knock_kb(uid: int, decided: bool | None = None) -> InlineKeyboardMarkup:
    """Под сообщением «🔔 Просится»: пустить или нет; после решения — можно передумать."""
    if decided is True:
        return InlineKeyboardMarkup(inline_keyboard=[[_btn("↩️ Передумал — закрыть", AccessSet(uid=uid, on=False))]])
    if decided is False:
        return InlineKeyboardMarkup(inline_keyboard=[[_btn("↩️ Всё-таки пустить", AccessSet(uid=uid, on=True))]])
    return InlineKeyboardMarkup(inline_keyboard=[[_btn("✅ Пустить", AccessSet(uid=uid, on=True)),
                                                  _btn("🔒 Не пускать", AccessSet(uid=uid, on=False))]])


def add_people_kb() -> ReplyKeyboardMarkup:
    """Кнопка Telegram «выбрать людей»: бот получит их id, даже если они ещё не писали боту."""
    pick = KeyboardButton(text="👤 Выбрать из контактов", request_users=KeyboardButtonRequestUsers(
        request_id=1, user_is_bot=False, max_quantity=10, request_name=True, request_username=True))
    return ReplyKeyboardMarkup(keyboard=[[pick], [KeyboardButton(text="❌ Отмена")]],
                               resize_keyboard=True, one_time_keyboard=True)


def courses_kb(items: list[tuple[Course, str]]) -> InlineKeyboardMarkup:
    """items — (курс, подпись со статусом)."""
    rows = [[_btn(label, Track(t=c.id))] for c, label in items]
    rows.append([_btn("🏠 Меню", Menu(action="home"))])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def game_kb(complete: bool) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="👀 Показать мой код", callback_data=Menu(action="code"))
    if complete:
        kb.button(text="📦 Скачать игру", callback_data=Menu(action="download"))
    kb.button(text="🏠 Меню", callback_data=Menu(action="home"))
    kb.adjust(1)
    return kb.as_markup()


def remind_kb(current: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for h in (15, 16, 17, 18, 19, 20):
        kb.button(text=("✅ " if h == current else "") + f"{h}:00", callback_data=RemindAt(hour=h))
    kb.button(text=("✅ " if current < 0 else "") + "🔕 Не напоминать", callback_data=RemindAt(hour=-1))
    kb.adjust(3, 3, 1)
    return kb.as_markup()


# --- статьи ---

def articles_list(articles: list[Article]) -> tuple[str, InlineKeyboardMarkup]:
    text = ("📚 <b>Почитать</b>\n\n"
            "Статьи о том, как делать игры в Roblox: с чего начать, как устроены режимы, "
            "как писать код и строить карту. Выбирай 👇")
    rows = [[_btn(f"{a.emoji} {a.title}", Read(a=a.id, page=0))] for a in articles]
    rows.append([_btn("🏠 Меню", Menu(action="home"))])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


def article_post(a: Article, url: str | None = None) -> tuple[str, InlineKeyboardMarkup, LinkPreviewOptions]:
    """Статья как пост в канале: заголовок, анонс, время чтения и кнопка «Читать».

    url — страница на telegra.ph: тогда «Читать» открывает её мгновенным просмотром, а под постом
    видна карточка-превью. Без url статья читается прямо в боте.
    """
    pages = len(a.pages)
    text = (f"{a.emoji} <b>{html.escape(a.title)}</b>\n\n{md(a.lead())}\n\n"
            f"⏱ {a.minutes()} мин · 📄 {pages} стр.")
    if url:
        text += f' · <a href="{html.escape(url)}">telegra.ph</a>'
        read = InlineKeyboardButton(text="📖 Читать", url=url)
        preview = LinkPreviewOptions(url=url, prefer_large_media=True)
    else:
        read = _btn("📖 Читать", Read(a=a.id, page=1))
        preview = LinkPreviewOptions(is_disabled=True)
    rows = [[read], [_btn("📚 Все статьи", Read(a="")), _btn("🏠 Меню", Menu(action="home"))]]
    return text, InlineKeyboardMarkup(inline_keyboard=rows), preview


def render_article(a: Article, page: int) -> tuple[str, InlineKeyboardMarkup]:
    """Страница статьи в боте, page — от 1 до числа страниц."""
    p = a.pages[page - 1]
    text = f"{a.emoji} <b>{html.escape(a.title)}</b> · <i>{page}/{len(a.pages)}</i>\n\n{md(p.text)}"
    if p.code:
        text += "\n\n" + code_block(p.code)
    nav = [_btn("◀️ Назад", Read(a=a.id, page=page - 1))] if page > 1 else []
    if page < len(a.pages):
        nav.append(_btn("Дальше ▶️", Read(a=a.id, page=page + 1)))
    rows = [nav] if nav else []
    rows.append([_btn("📚 Все статьи", Read(a="")), _btn("🏠 Меню", Menu(action="home"))])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)
