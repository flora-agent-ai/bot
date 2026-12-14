"""Обработчики Telegram: меню, курсы, прохождение урока, ответы, квиз, игра ученика, статьи."""

import html
import random
import re
from dataclasses import dataclass, field
from datetime import date, datetime

from aiogram import BaseMiddleware, Bot, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.types import (BufferedInputFile, CallbackQuery, FSInputFile, LinkPreviewOptions, Message,
                           MessageOriginUser, PollAnswer, ReplyKeyboardRemove, TelegramObject)

from . import game, progress, ui
from .config import Settings
from .content import INTERACTIVE, Article, AskStep, AssembleStep, ChoiceStep, Course, PollStep
from .db import DB, Progress, User
from .quiz import QuizBank

router = Router()


@dataclass
class AppContext:
    settings: Settings
    db: DB
    courses: dict[str, Course]
    articles: list[Article]
    quiz: QuizBank
    article_urls: dict[str, str] = field(default_factory=dict)  # статьи на telegra.ph
    cover_ids: dict[str, str] = field(default_factory=dict)     # обложки, уже загруженные в Telegram
    knocked: dict[int, str] = field(default_factory=dict)        # кто просился: id → имя (за этот запуск)
    adding: set[int] = field(default_factory=set)                 # администратор сейчас добавляет учеников

    def is_admin(self, user_id: int) -> bool:
        return bool(self.settings.admin_id) and user_id == self.settings.admin_id

    def is_open(self) -> bool:
        """Бот открыт всем: не задан ни администратор, ни ученики."""
        return self.settings.is_open() and not self.db.access_rows()

    def is_allowed(self, user_id: int, username: str | None = None) -> bool:
        """Администратор — всегда; дальше решение из бота («Пустить»/«Закрыть»), потом ALLOWED_USERS из .env."""
        if self.is_admin(user_id):
            return True
        state = self.db.access_state(user_id, username)
        if state is not None:
            return state
        if self.settings.allowed_users.strip():
            ids, names = self.settings.allowed
            if user_id in ids or (username and username.lower() in names):
                return True
        return self.is_open()

    def grant(self, user_id: int, username: str | None, name: str = "") -> None:
        today = self.today().isoformat()
        self.db.set_access(str(user_id), True, name, today)
        if username and self.db.access_state(0, username) is False:  # ник был закрыт — открываем и его
            self.db.set_access(username, True, name, today)

    def revoke(self, user_id: int, username: str | None) -> None:
        today = self.today().isoformat()
        self.db.set_access(str(user_id), False, "", today)
        if username:
            self.db.set_access(username, False, "", today)

    def today(self) -> date:
        return datetime.now(self.settings.tz).date()

    def course(self, track: str) -> Course:
        return self.courses.get(track) or next(iter(self.courses.values()))

    def course_open(self, user_id: int, course: Course) -> bool:
        """Курс открыт, если у него нет предшественника или тот пройден целиком."""
        if not course.requires or self.settings.unlock_all:
            return True
        prev = self.courses[course.requires]
        return self.db.get_progress(user_id, prev.id).day_done >= prev.total_days

    def availability(self, prog: Progress) -> progress.Availability:
        course = self.course(prog.track)
        if not self.course_open(prog.user_id, course):
            return progress.Availability(None, "locked")
        return progress.next_lesson(prog.day_done, prog.day_done_on, self.today(), course.total_days,
                                    set(course.days), self.settings.unlock_all)

    def active(self, user: User) -> tuple[Course, Progress]:
        course = self.course(user.track)
        return course, self.db.get_progress(user.id, course.id)

    def touch(self, user: User, **fields) -> None:
        """Сохраняет изменения ученика и продлевает серию дней — на каждое полезное действие."""
        today = self.today()
        streak = progress.touch_streak(user.streak, user.last_active, today)
        self.db.update_user(user.id, streak=streak, last_active=today.isoformat(), **fields)


def ensure(ctx: AppContext, message: Message) -> User:
    u = message.from_user
    return ctx.db.ensure_user(u.id, u.first_name or "", ctx.settings.default_remind_hour, u.username or "")


# --- доступ: только ученики, которых пустил администратор ---

class AccessMiddleware(BaseMiddleware):
    async def __call__(self, handler, event: TelegramObject, data: dict):
        user = data.get("event_from_user")
        ctx: AppContext = data["ctx"]
        if user is None or ctx.is_allowed(user.id, user.username):
            return await handler(event, data)
        if isinstance(event, Message):
            await event.answer("🔒 Это закрытый курс. Попроси администратора открыть тебе доступ.\n"
                               f"Твой номер в Telegram: <code>{user.id}</code>")
        elif isinstance(event, CallbackQuery):
            await event.answer("🔒 Доступ закрыт", show_alert=True)
        await knock(data["bot"], ctx, user)


async def knock(bot: Bot, ctx: AppContext, user) -> None:
    """Сообщает администратору о новом человеке — один раз за запуск бота."""
    if not ctx.settings.admin_id or user.id in ctx.knocked:
        return
    who = html.escape(user.full_name or "без имени") + (f" @{html.escape(user.username)}" if user.username else "")
    ctx.knocked[user.id] = who
    try:
        await bot.send_message(ctx.settings.admin_id,
                               f"🔔 Просится в бота: <b>{who}</b>, id <code>{user.id}</code>",
                               reply_markup=ui.knock_kb(user.id))
    except TelegramAPIError:
        pass


for observer in (router.message, router.callback_query, router.poll_answer):
    observer.outer_middleware(AccessMiddleware())


# --- меню ---

def replaying(prog: Progress) -> bool:
    """Ученик повторяет уже пройденный урок: опыт не начисляется, открытие следующих дней не сдвигается."""
    return prog.cur_day is not None and prog.cur_day <= prog.day_done


def lesson_label(ctx: AppContext, user: User) -> str | None:
    course, prog = ctx.active(user)
    if prog.cur_day:
        return f"▶️ Продолжить {'повтор урока' if replaying(prog) else 'урок'} {prog.cur_day}"
    av = ctx.availability(prog)
    if av.reason == "ok":
        return f"▶️ Урок {av.day}: {course.plan[av.day - 1].title}"
    return None


def menu_text(ctx: AppContext, user: User) -> str:
    course, prog = ctx.active(user)
    av = ctx.availability(prog)
    lines = [f"{course.emoji} <b>{html.escape(course.title)}</b>", f"Проект: {html.escape(course.project)}", ""]
    if prog.cur_day:
        what = "повторяешь урок" if replaying(prog) else "остановился на уроке"
        lines.append(f"Ты {what} {prog.cur_day} — продолжим?")
    elif av.reason == "ok":
        plan = course.plan[av.day - 1]
        lines.append(f"Сегодня: <b>{plan.title}</b> — {plan.goal}.")
    elif av.reason == "tomorrow":
        lines.append(f"✅ Урок на сегодня пройден! Урок {av.day} откроется завтра 🌙")
    elif av.reason == "not_ready":
        lines.append(f"Урок {av.day} ещё готовится ✍️ Скоро пришлём!")
    elif av.reason == "locked":
        lines.append(f"🔒 Курс откроется после курса «{ctx.courses[course.requires].title}».")
    else:
        lines.append("🏆 Курс пройден! Загляни в «🗺 Курсы» — там есть что ещё пройти.")
    if prog.day_done and av.reason != "finished":
        lines.append("А пока — тренируйся в квизе 🎲")
    return "\n".join(lines)


def menu_kb(ctx: AppContext, user: User):
    _, prog = ctx.active(user)
    return ui.main_menu(lesson_label(ctx, user), prog.day_done > 0, ctx.is_admin(user.id))


async def show_menu(message: Message, ctx: AppContext, user: User) -> None:
    await message.answer(menu_text(ctx, user), reply_markup=menu_kb(ctx, user))


@router.message(CommandStart())
async def start(message: Message, ctx: AppContext) -> None:
    user = ensure(ctx, message)
    if not user.last_active:
        await message.answer(
            f"Привет, {html.escape(user.name or 'друг')}! 👋\n\n"
            "Я научу тебя писать скрипты для Roblox на языке <b>Luau</b>.\n"
            "Каждый день — короткий урок с фактами и заданиями, а в конце — своя игра! 🎮"
        )
    await show_menu(message, ctx, user)


@router.message(Command("menu"))
async def menu_cmd(message: Message, ctx: AppContext) -> None:
    await show_menu(message, ctx, ensure(ctx, message))


@router.callback_query(ui.Menu.filter(F.action == "home"))
async def menu_home(cb: CallbackQuery, ctx: AppContext) -> None:
    user = ctx.db.get_user(cb.from_user.id)
    await cb.answer()
    if user:
        await show_menu(cb.message, ctx, user)


@router.callback_query(ui.Menu.filter(F.action == "progress"))
async def show_progress(cb: CallbackQuery, ctx: AppContext) -> None:
    user = ctx.db.get_user(cb.from_user.id)
    await cb.answer()
    if not user:
        return
    title, to_next = progress.rank(user.xp)
    lines = ["🏆 <b>Твой прогресс</b>", ""]
    for course in ctx.courses.values():
        done = ctx.db.get_progress(user.id, course.id).day_done
        bar = "".join("🟩" if d <= done else "⬜" for d in range(1, course.total_days + 1))
        lines.append(f"{course.emoji} {bar} {done}/{course.total_days}")
    lines += ["", f"Звание: {title}",
              f"Опыт: {user.xp} XP" + (f" (до следующего звания {to_next})" if to_next else ""),
              f"Серия: 🔥 {user.streak} дн. подряд",
              f"Рекорд квиза: {user.quiz_best} правильных подряд"]
    await cb.message.answer("\n".join(lines), reply_markup=menu_kb(ctx, user))


@router.callback_query(ui.Menu.filter(F.action == "time"))
async def remind_menu(cb: CallbackQuery, ctx: AppContext) -> None:
    user = ctx.db.get_user(cb.from_user.id)
    await cb.answer()
    if user:
        await cb.message.answer("⏰ Во сколько напоминать про урок?", reply_markup=ui.remind_kb(user.remind_hour))


@router.callback_query(ui.RemindAt.filter())
async def remind_set(cb: CallbackQuery, callback_data: ui.RemindAt, ctx: AppContext) -> None:
    ctx.db.update_user(cb.from_user.id, remind_hour=callback_data.hour)
    await cb.answer("Готово!")
    text = ("🔕 Напоминания выключены" if callback_data.hour < 0
            else f"⏰ Буду напоминать в {callback_data.hour}:00")
    await cb.message.edit_text(text, reply_markup=ui.remind_kb(callback_data.hour))


# --- курсы ---

def course_label(ctx: AppContext, user: User, course: Course) -> str:
    done = ctx.db.get_progress(user.id, course.id).day_done
    if not ctx.course_open(user.id, course):
        status = "🔒"
    elif done >= course.total_days:
        status = "✅ пройден"
    else:
        status = f"{done}/{course.total_days}"
    mark = " · сейчас" if course.id == user.track else ""
    return f"{course.emoji} {course.title} — {status}{mark}"


@router.callback_query(ui.Menu.filter(F.action == "courses"))
async def courses_menu(cb: CallbackQuery, ctx: AppContext) -> None:
    user = ctx.db.get_user(cb.from_user.id)
    await cb.answer()
    if not user:
        return
    lines = ["🗺 <b>Курсы</b>", ""]
    for c in ctx.courses.values():
        lines.append(f"{c.emoji} <b>{html.escape(c.title)}</b> — {c.total_days} дн.\n{html.escape(c.about)}")
        if c.requires:
            lines.append(f"<i>Откроется после курса «{html.escape(ctx.courses[c.requires].title)}».</i>")
        lines.append("")
    items = [(c, course_label(ctx, user, c)) for c in ctx.courses.values()]
    await cb.message.answer("\n".join(lines).strip(), reply_markup=ui.courses_kb(items))


@router.callback_query(ui.Track.filter())
async def choose_course(cb: CallbackQuery, callback_data: ui.Track, ctx: AppContext) -> None:
    user = ctx.db.get_user(cb.from_user.id)
    course = ctx.courses.get(callback_data.t)
    if not user or not course:
        await cb.answer()
        return
    if not ctx.course_open(user.id, course):
        await cb.answer(f"🔒 Сначала пройди курс «{ctx.courses[course.requires].title}»", show_alert=True)
        return
    ctx.db.update_user(user.id, track=course.id)
    await cb.answer(f"{course.emoji} {course.title}")
    await show_menu(cb.message, ctx, ctx.db.get_user(user.id))


# --- урок ---

@router.callback_query(ui.Menu.filter(F.action == "lesson"))
async def lesson_start(cb: CallbackQuery, ctx: AppContext, bot: Bot) -> None:
    user = ctx.db.get_user(cb.from_user.id)
    if not user:
        await cb.answer()
        return
    course, prog = ctx.active(user)
    if prog.cur_day:  # продолжаем с того же шага
        await cb.answer()
        await send_step(bot, ctx, user.id, course, prog.cur_day, prog.cur_step)
        return
    av = ctx.availability(prog)
    if av.reason != "ok":
        await cb.answer("Этот урок пока закрыт 🌙", show_alert=True)
        return
    ctx.db.update_progress(user.id, course.id, cur_day=av.day, cur_step=0, scratch={})
    await cb.answer()
    await send_step(bot, ctx, user.id, course, av.day, 0)


@router.callback_query(ui.Menu.filter(F.action == "replay"))
async def replay_menu(cb: CallbackQuery, ctx: AppContext) -> None:
    await cb.answer()
    user = ctx.db.get_user(cb.from_user.id)
    if not user:
        return
    course, prog = ctx.active(user)
    if not prog.day_done:
        await cb.message.answer("Повторять пока нечего — пройди первый урок 🙂", reply_markup=menu_kb(ctx, user))
        return
    await cb.message.answer(f"🔁 <b>Какой урок повторить?</b> {course.emoji} {html.escape(course.title)}\n\n"
                            "Опыт за повтор не начисляется, зато тема освежится, а кусочек игры "
                            "соберётся заново.", reply_markup=ui.replay_kb(course, prog.day_done))


@router.callback_query(ui.Replay.filter())
async def replay_start(cb: CallbackQuery, callback_data: ui.Replay, ctx: AppContext, bot: Bot) -> None:
    user = ctx.db.get_user(cb.from_user.id)
    course = ctx.courses.get(callback_data.t)
    day = callback_data.day
    if not user or not course:
        await cb.answer()
        return
    prog = ctx.db.get_progress(user.id, course.id)
    if day > prog.day_done or day not in course.days:
        await cb.answer("Этот урок ещё не пройден 🙂", show_alert=True)
        return
    if prog.cur_day and not replaying(prog):
        await cb.answer(f"Сначала закончи урок {prog.cur_day} 🙂", show_alert=True)
        return
    await cb.answer()
    ctx.db.update_user(user.id, track=course.id)
    ctx.db.update_progress(user.id, course.id, cur_day=day, cur_step=0, scratch={})
    await send_step(bot, ctx, user.id, course, day, 0)


async def send_step(bot: Bot, ctx: AppContext, chat_id: int, course: Course, day: int, idx: int) -> None:
    lesson = course.days[day]
    step = lesson.steps[idx]
    total = len(lesson.steps)
    if isinstance(step, ChoiceStep):
        text, kb = ui.render_choice(course, step, day, idx, total)
    elif isinstance(step, AssembleStep):
        prog = ctx.db.get_progress(chat_id, course.id)
        text, kb = ui.render_assemble(course, step, day, idx, total, prog.scratch.get("picked", []),
                                      vars=vars_for(ctx, chat_id, course))
    elif isinstance(step, AskStep):
        text, kb = ui.render_ask(course, step, day, idx, total)
    elif isinstance(step, PollStep):
        msg = await bot.send_poll(
            chat_id, question=step.question, options=step.options, type="quiz", is_anonymous=False,
            correct_option_ids=[step.answer], explanation=step.explain or None,
        )
        ctx.db.save_poll(msg.poll.id, chat_id, course.id, day, idx, step.answer)
        return
    else:
        text, kb = ui.render_info(course, step, day, idx, total)
    await bot.send_message(chat_id, text, reply_markup=kb)


def vars_for(ctx: AppContext, user_id: int, course: Course) -> dict[str, str]:
    return {**course.var_defaults(), **ctx.db.get_vars(user_id)}


def current(ctx: AppContext, user_id: int, track: str, day: int, idx: int):
    """(курс, прогресс, шаг), если кнопка относится к текущему шагу ученика; иначе None."""
    course = ctx.courses.get(track)
    if course is None:
        return None
    prog = ctx.db.get_progress(user_id, track)
    if prog.cur_day != day or prog.cur_step != idx or day not in course.days:
        return None
    return course, prog, course.days[day].steps[idx]


async def mark_solved(bot: Bot, ctx: AppContext, user: User, prog: Progress, course: Course, day: int, idx: int,
                      correct: bool, explain: str) -> None:
    """Шаг решён: начисляем опыт и показываем пояснение с кнопкой «Дальше»."""
    attempts = prog.scratch.get("attempts", 0)
    xp = progress.xp_for_attempt(attempts) if correct and not replaying(prog) else 0
    ctx.touch(user, xp=user.xp + xp)
    ctx.db.update_progress(user.id, course.id, scratch={**prog.scratch, "solved": True})
    total = len(course.days[day].steps)
    if correct:
        head = random.choice(ui.PRAISE) + (f" +{xp} XP" if xp else "")
    else:
        head = "Не страшно — теперь ты это знаешь 👍"
    text = head + (f"\n\n💡 {ui.md(explain)}" if explain else "")
    await bot.send_message(user.id, text, reply_markup=ui.next_button(course.id, day, idx, idx + 1 == total))


@router.callback_query(ui.Answer.filter())
async def on_answer(cb: CallbackQuery, callback_data: ui.Answer, ctx: AppContext, bot: Bot) -> None:
    d = callback_data
    found = current(ctx, cb.from_user.id, d.t, d.day, d.step)
    if not found or not isinstance(found[2], ChoiceStep) or found[1].scratch.get("solved"):
        await cb.answer("Это задание уже позади ✅")
        return
    course, prog, step = found
    if d.opt != step.answer:
        ctx.db.update_progress(prog.user_id, course.id,
                               scratch={**prog.scratch, "attempts": prog.scratch.get("attempts", 0) + 1})
        await cb.answer("Не совсем! " + (step.hint or "Попробуй ещё раз 🙂"), show_alert=True)
        return
    await cb.answer("✅")
    await cb.message.edit_reply_markup(reply_markup=None)
    user = ctx.db.get_user(cb.from_user.id)
    await mark_solved(bot, ctx, user, prog, course, d.day, d.step, True, step.explain)


@router.callback_query(ui.Piece.filter())
async def on_piece(cb: CallbackQuery, callback_data: ui.Piece, ctx: AppContext, bot: Bot) -> None:
    d = callback_data
    found = current(ctx, cb.from_user.id, d.t, d.day, d.step)
    if not found or not isinstance(found[2], AssembleStep) or found[1].scratch.get("solved"):
        await cb.answer("Это задание уже позади ✅")
        return
    course, prog, step = found
    day, idx = d.day, d.step
    total = len(course.days[day].steps)
    vars = vars_for(ctx, prog.user_id, course)
    picked = prog.scratch.get("picked", [])
    if d.idx < 0:
        picked = []
    elif d.idx in picked:  # двойное нажатие по одной кнопке
        await cb.answer()
        return
    else:
        picked = picked + [d.idx]
    note = ""
    if len(picked) == len(step.pieces):
        order = ui.assemble_order(step, course.id, day, idx)
        if [order[i] for i in picked] == step.pieces:
            ctx.db.update_progress(prog.user_id, course.id, scratch={**prog.scratch, "picked": picked})
            if step.project:
                code = game.fill("\n".join(step.pieces), vars)
                ctx.db.save_part(prog.user_id, course.id, step.project, day, idx, code)
                note = f"📦 Сохранено в твою игру → скрипт <b>{step.project}</b>"
            elif step.output:
                note = f"▶️ Вывод: <code>{html.escape(step.output)}</code>"
            await cb.answer("✅")
            text, _ = ui.render_assemble(course, step, day, idx, total, picked, note, vars)
            await cb.message.edit_text(text, reply_markup=None)
            user = ctx.db.get_user(cb.from_user.id)
            await mark_solved(bot, ctx, user, prog, course, day, idx, True, step.explain)
            return
        prog.scratch["attempts"] = prog.scratch.get("attempts", 0) + 1
        picked = []
        note = "❌ Не тот порядок. " + ui.md(step.hint or "Попробуй ещё раз!")
    ctx.db.update_progress(prog.user_id, course.id, scratch={**prog.scratch, "picked": picked})
    await cb.answer()
    text, kb = ui.render_assemble(course, step, day, idx, total, picked, note, vars)
    await cb.message.edit_text(text, reply_markup=kb)


async def save_answer(bot: Bot, ctx: AppContext, user: User, prog: Progress, course: Course, day: int, idx: int,
                      step: AskStep, value: str) -> None:
    ctx.db.set_var(user.id, step.key, value)
    explain = f"Записал: <b>{html.escape(value)}</b>"
    if step.explain:
        explain += "\n" + ui.md(step.explain)
    ctx.touch(user)
    ctx.db.update_progress(user.id, course.id, scratch={**prog.scratch, "solved": True})
    total = len(course.days[day].steps)
    await bot.send_message(user.id, "👍 " + explain,
                           reply_markup=ui.next_button(course.id, day, idx, idx + 1 == total))


@router.callback_query(ui.Skip.filter())
async def on_skip(cb: CallbackQuery, callback_data: ui.Skip, ctx: AppContext, bot: Bot) -> None:
    d = callback_data
    found = current(ctx, cb.from_user.id, d.t, d.day, d.step)
    await cb.answer()
    if not found or not isinstance(found[2], AskStep) or found[1].scratch.get("solved"):
        return
    course, prog, step = found
    await cb.message.edit_reply_markup(reply_markup=None)
    await save_answer(bot, ctx, ctx.db.get_user(cb.from_user.id), prog, course, d.day, d.step, step, step.default)


@router.poll_answer()
async def on_poll_answer(answer: PollAnswer, ctx: AppContext, bot: Bot) -> None:
    poll = ctx.db.get_poll(answer.poll_id)
    if not poll or not answer.user:
        return
    found = current(ctx, answer.user.id, poll["track"], poll["day"], poll["step"])
    if not found or not isinstance(found[2], PollStep) or found[1].scratch.get("solved"):
        return
    course, prog, _ = found
    correct = answer.option_ids == [poll["answer"]]
    # Пояснение Telegram показывает сам внутри викторины — не дублируем его
    await mark_solved(bot, ctx, ctx.db.get_user(answer.user.id), prog, course, poll["day"], poll["step"],
                      correct, "")


@router.callback_query(ui.Done.filter())
async def on_done(cb: CallbackQuery, callback_data: ui.Done, ctx: AppContext, bot: Bot) -> None:
    d = callback_data
    found = current(ctx, cb.from_user.id, d.t, d.day, d.step)
    if not found:
        await cb.answer()
        return
    course, prog, step = found
    if isinstance(step, INTERACTIVE) and not prog.scratch.get("solved"):
        await cb.answer("Сначала ответь на вопрос 🙂", show_alert=True)
        return
    await cb.answer()
    await cb.message.edit_reply_markup(reply_markup=None)
    user = ctx.db.get_user(cb.from_user.id)
    if d.step + 1 < len(course.days[d.day].steps):
        ctx.touch(user)
        ctx.db.update_progress(user.id, course.id, cur_step=d.step + 1, scratch={})
        await send_step(bot, ctx, user.id, course, d.day, d.step + 1)
    else:
        await finish_day(bot, ctx, user, prog, course, d.day)


async def finish_day(bot: Bot, ctx: AppContext, user: User, prog: Progress, course: Course, day: int) -> None:
    if replaying(prog):
        ctx.touch(user)
        ctx.db.update_progress(user.id, course.id, cur_day=None, cur_step=0, scratch={})
        await bot.send_message(user.id, f"🔁 <b>Урок {day} повторён!</b> Молодец 💪\n"
                                        "Повторение — лучший способ запомнить.", reply_markup=menu_kb(ctx, user))
        return
    ctx.touch(user, xp=user.xp + progress.XP_DAY_BONUS)
    ctx.db.update_progress(user.id, course.id, day_done=max(day, prog.day_done),
                           day_done_on=ctx.today().isoformat(), cur_day=None, cur_step=0, scratch={})
    user = ctx.db.get_user(user.id)
    title, _ = progress.rank(user.xp)
    if day == course.total_days:
        text = (f"🏆 <b>Курс «{html.escape(course.title)}» пройден!</b>\n\n"
                f"Ты сам собрал свою игру. Звание: {title}, опыт: {user.xp} XP.")
        unlocked = [c for c in ctx.courses.values() if c.requires == course.id]
        if unlocked:
            text += "\n\n🔓 Открылся новый курс: " + ", ".join(f"{c.emoji} {html.escape(c.title)}" for c in unlocked)
            text += "\nВыбери его в «🗺 Курсы»."
        await bot.send_message(user.id, text)
        await send_game(bot, ctx, user.id, course)
        return
    plan = course.plan[day]
    text = (f"🎉 <b>День {day} пройден!</b> +{progress.XP_DAY_BONUS} XP\n\n"
            f"Серия: 🔥 {user.streak} дн. · Звание: {title}\n"
            f"Завтра: <b>{plan.title}</b> — {plan.goal}.\n\n"
            "А пока можешь потренироваться в квизе 🎲 или почитать статьи 📚")
    await bot.send_message(user.id, text, reply_markup=menu_kb(ctx, user))


# --- игра ученика ---

PUBLISH_HOWTO = (
    "🎮 <b>Как запустить и опубликовать свою игру</b> (на компьютере):\n\n"
    "1. Скачай <b>Roblox Studio</b> с create.roblox.com — он бесплатный.\n"
    "2. Открой Studio, войди в аккаунт Roblox и открой этот файл: <b>File → Open from File</b>.\n"
    "3. Нажми <b>▶ Play</b> и проверь свою игру.\n"
    "4. Нажми <b>File → Publish to Roblox</b>, придумай описание — и игра появится на Roblox.\n"
    "5. В настройках игры сделай её <b>публичной</b> и отправь ссылку друзьям — "
    "играть можно и с телефона 📱\n\n"
    "Свои скрипты ты найдёшь в Studio слева: <b>ServerScriptService → {files}</b>."
)


def game_name(ctx: AppContext, user_id: int, course: Course) -> str:
    return vars_for(ctx, user_id, course).get(course.name_var) or course.title


def game_status_text(ctx: AppContext, user_id: int, course: Course) -> tuple[str, bool]:
    parts = ctx.db.get_parts(user_id, course.id)
    st = game.status(course, parts)
    lines = [f"🧰 <b>Твоя игра «{html.escape(game_name(ctx, user_id, course))}»</b> · {course.emoji}",
             f"Собрано кусочков: {st.collected} из {st.total}", ""]
    for day, idx, step in course.project_steps():
        mark = "✅" if (day, idx) in parts else "⬜"
        lines.append(f"{mark} День {day}: {course.plan[day - 1].goal} → <code>{step.project}</code>")
    if st.complete:
        lines += ["", "Игра готова! Скачай файл и открой его в Roblox Studio 🚀"]
    else:
        lines += ["", "Когда соберёшь все кусочки, здесь появится кнопка «Скачать игру» 📦"]
    return "\n".join(lines), st.complete


async def send_game(bot: Bot, ctx: AppContext, user_id: int, course: Course) -> None:
    xml = game.build_place(game.script_sources(course, ctx.db.get_parts(user_id, course.id)), course.map)
    name = game_name(ctx, user_id, course)
    filename = (game.sanitize_name(name).replace(" ", "_") or course.id) + ".rbxlx"
    await bot.send_document(user_id, BufferedInputFile(xml.encode("utf-8"), filename=filename),
                            caption=f"📦 Твоя игра «{html.escape(name)}» — открой её в Roblox Studio!")
    files = ", ".join(f.name for f in course.game)
    await bot.send_message(user_id, PUBLISH_HOWTO.format(files=files), reply_markup=ui.game_kb(True))


@router.callback_query(ui.Menu.filter(F.action == "game"))
async def game_menu(cb: CallbackQuery, ctx: AppContext) -> None:
    await cb.answer()
    user = ctx.db.get_user(cb.from_user.id)
    if user:
        text, complete = game_status_text(ctx, user.id, ctx.active(user)[0])
        await cb.message.answer(text, reply_markup=ui.game_kb(complete))


@router.callback_query(ui.Menu.filter(F.action == "code"))
async def game_code(cb: CallbackQuery, ctx: AppContext) -> None:
    await cb.answer()
    user = ctx.db.get_user(cb.from_user.id)
    if not user:
        return
    course = ctx.active(user)[0]
    sources = game.script_sources(course, ctx.db.get_parts(user.id, course.id))
    for name, (cls, src) in sources.items():
        if "-- День" in src:
            await cb.message.answer(f"📄 <b>{name}</b> ({cls})\n" + ui.code_block(src.strip()))
    _, complete = game_status_text(ctx, user.id, course)
    await cb.message.answer("Это всё, что ты собрал сам 💪", reply_markup=ui.game_kb(complete))


@router.callback_query(ui.Menu.filter(F.action == "download"))
async def game_download(cb: CallbackQuery, ctx: AppContext, bot: Bot) -> None:
    user = ctx.db.get_user(cb.from_user.id)
    if not user:
        await cb.answer()
        return
    course = ctx.active(user)[0]
    if not game.status(course, ctx.db.get_parts(user.id, course.id)).complete:
        await cb.answer("Сначала собери все кусочки 🧩", show_alert=True)
        return
    await cb.answer()
    await send_game(bot, ctx, user.id, course)


# --- статьи «Почитать» ---

@router.callback_query(ui.Read.filter())
async def read(cb: CallbackQuery, callback_data: ui.Read, ctx: AppContext) -> None:
    await cb.answer()
    article = next((a for a in ctx.articles if a.id == callback_data.a), None)
    if article is None:
        text, kb = ui.articles_list(ctx.articles)
        await cb.message.answer(text, reply_markup=kb)
        return
    page = min(max(callback_data.page, 0), len(article.pages))
    if page == 0:  # пост, как в канале: обложка, анонс и «Читать»
        text, kb, preview = ui.article_post(article, ctx.article_urls.get(article.id))
        if article.cover:
            photo = ctx.cover_ids.get(article.id) or FSInputFile(article.cover)
            msg = await cb.message.answer_photo(photo, caption=text, reply_markup=kb)
            if msg.photo:
                ctx.cover_ids[article.id] = msg.photo[-1].file_id
        else:
            await cb.message.answer(text, reply_markup=kb, link_preview_options=preview)
        return
    text, kb = ui.render_article(article, page)
    preview = LinkPreviewOptions(is_disabled=True)
    # Страницы листаются на месте (у них и у поста без обложки есть «Все статьи»); пост с фото — новым сообщением
    markup = cb.message.reply_markup
    buttons = [b.callback_data for row in markup.inline_keyboard for b in row] if markup else []
    if not cb.message.photo and ui.Read(a="").pack() in buttons:
        try:
            await cb.message.edit_text(text, reply_markup=kb, link_preview_options=preview)
            return
        except TelegramBadRequest:
            pass
    await cb.message.answer(text, reply_markup=kb, link_preview_options=preview)


@router.message(Command("read"))
async def read_cmd(message: Message, ctx: AppContext) -> None:
    ensure(ctx, message)
    text, kb = ui.articles_list(ctx.articles)
    await message.answer(text, reply_markup=kb)


# --- бесконечный квиз ---

@router.message(Command("quiz"))
async def quiz_cmd(message: Message, ctx: AppContext) -> None:
    await send_quiz(message, ctx, ensure(ctx, message))


@router.callback_query(ui.Menu.filter(F.action == "quiz"))
async def quiz_cb(cb: CallbackQuery, ctx: AppContext) -> None:
    user = ctx.db.get_user(cb.from_user.id)
    await cb.answer()
    if user:
        try:
            await cb.message.edit_reply_markup(reply_markup=None)
        except TelegramBadRequest:
            pass
        await send_quiz(cb.message, ctx, user)


async def send_quiz(message: Message, ctx: AppContext, user: User) -> None:
    course, prog = ctx.active(user)
    if prog.day_done == 0:
        await message.answer(f"Квиз откроется после первого урока курса «{html.escape(course.title)}» 🔒 Начнём?",
                             reply_markup=menu_kb(ctx, user))
        return
    wait = None
    if ctx.db.unseen_count(user.id, course.id, prog.day_done) == 0 and ctx.quiz.client:
        wait = await message.answer("🤖 Придумываю новые вопросы…")
    q = await ctx.quiz.next_for(user.id, course.id, prog.day_done)
    if wait:
        await wait.delete()
    if q is None:
        await message.answer("Вопросов пока нет — загляни чуть позже 🙂")
        return
    ctx.db.update_user(user.id, quiz_qid=q.id)
    text, kb = ui.render_quiz(q, user.quiz_combo, course)
    await message.answer(text, reply_markup=kb)


@router.callback_query(ui.QuizAnswer.filter())
async def on_quiz_answer(cb: CallbackQuery, callback_data: ui.QuizAnswer, ctx: AppContext) -> None:
    user = ctx.db.get_user(cb.from_user.id)
    if not user or user.quiz_qid != callback_data.qid:
        await cb.answer("Этот вопрос уже позади ✅")
        return
    q = ctx.db.get_question(callback_data.qid)
    ctx.db.mark_seen(user.id, q.id)
    correct = callback_data.opt == q.answer
    combo = user.quiz_combo + 1 if correct else 0
    ctx.touch(user, quiz_qid=None, quiz_combo=combo, quiz_best=max(user.quiz_best, combo),
              xp=user.xp + (progress.XP_QUIZ if correct else 0))
    await cb.answer()
    await cb.message.edit_reply_markup(reply_markup=None)
    if correct:
        head = f"✅ {random.choice(ui.PRAISE)} +{progress.XP_QUIZ} XP" + (f" · комбо 🔥{combo}" if combo >= 2 else "")
        if combo > user.quiz_best and combo >= 3:
            head += "\n🏅 Новый рекорд!"
    else:
        head = f"❌ Правильный ответ: <code>{html.escape(q.options[q.answer])}</code>"
    text = head + (f"\n\n💡 {ui.md(q.explain)}" if q.explain else "")
    await cb.message.answer(text, reply_markup=ui.quiz_next_kb())


# --- администратор: прогресс учеников ---

def short_date(iso: str | None) -> str:
    if not iso:
        return "ещё не занимался"
    y, m, d = iso.split("-")
    return f"{d}.{m}.{y}"


def who(u: User) -> str:
    return f"<b>{html.escape(u.name or str(u.id))}</b>" + (f" @{html.escape(u.username)}" if u.username else "")


def admin_overview(ctx: AppContext) -> tuple[str, list[tuple[int, str]]]:
    users = ctx.db.all_users(with_blocked=True)
    today = ctx.today().isoformat()
    lines = ["👑 <b>Ученики</b>",
             f"Всего: {len(users)} · сегодня занимались: {sum(u.last_active == today for u in users)}"]
    shown = users[:25]
    for u in shown:
        marks = ""
        if ctx.is_admin(u.id):
            marks += " 👑"
        if not ctx.is_allowed(u.id, u.username):
            marks += " 🔒 нет доступа"
        if u.blocked:
            marks += " 🚫 заблокировал бота"
        done = " · ".join(f"{c.emoji} {ctx.db.get_progress(u.id, c.id).day_done}/{c.total_days}"
                          for c in ctx.courses.values())
        lines += ["", f"👤 {who(u)}{marks}", f"{done} · ⭐ {u.xp} XP · 🔥 {u.streak}",
                  f"Последний раз: {short_date(u.last_active)}"]
    if len(users) > len(shown):
        lines += ["", f"…и ещё {len(users) - len(shown)} — смотри по кнопкам"]
    waiting = waiting_keys(ctx, users)
    if waiting:
        lines += ["", "Есть доступ, но ещё не заходили: " + ", ".join(waiting)]
    if ctx.is_open():
        lines += ["", "⚠️ Бот открыт всем: в .env не задан ADMIN_ID."]
    return "\n".join(lines), [(u.id, f"👤 {u.name or u.id}") for u in users[:50]]


def waiting_keys(ctx: AppContext, users: list[User]) -> list[str]:
    """Кого пустили (в .env или из бота), но кто ещё ни разу не писал боту."""
    seen_ids = {str(u.id) for u in users}
    seen_names = {u.username.lower() for u in users if u.username}
    ids, names = ctx.settings.allowed
    keys = {str(i) for i in ids} | names
    for row in ctx.db.access_rows():
        if row["allowed"]:
            keys.add(row["key"])
        else:
            keys.discard(row["key"])
    out = []
    for k in sorted(keys):
        if k.isdigit() and k not in seen_ids:
            out.append(f"<code>{k}</code>")
        elif not k.isdigit() and k not in seen_names:
            out.append("@" + html.escape(k))
    return out


def admin_user_text(ctx: AppContext, uid: int) -> str:
    u = ctx.db.get_user(uid)
    if not u:
        return "Такого ученика нет 🤷"
    title, _ = progress.rank(u.xp)
    remind = f"в {u.remind_hour}:00" if u.remind_hour >= 0 else "выключены"
    access = "👑 администратор" if ctx.is_admin(u.id) else ("✅ есть" if ctx.is_allowed(u.id, u.username) else "🔒 нет")
    lines = [f"👤 {who(u)} · id <code>{u.id}</code>",
             f"Доступ: {access}" + (" · 🚫 заблокировал бота" if u.blocked else ""),
             f"Звание: {title} · ⭐ {u.xp} XP · 🔥 {u.streak} дн. подряд",
             f"Квиз: рекорд {u.quiz_best} подряд · напоминания {remind}",
             f"Последний раз: {short_date(u.last_active)}"]
    names = {k: v for k, v in ctx.db.get_vars(uid).items()}
    for c in ctx.courses.values():
        prog = ctx.db.get_progress(uid, c.id)
        bar = "".join("🟩" if d <= prog.day_done else "⬜" for d in range(1, c.total_days + 1))
        st = game.status(c, ctx.db.get_parts(uid, c.id))
        lines += ["", f"{c.emoji} <b>{html.escape(c.title)}</b>" + (" · сейчас" if c.id == u.track else ""),
                  f"{bar} {prog.day_done}/{c.total_days}" +
                  (f" · последний урок {short_date(prog.day_done_on)}" if prog.day_done_on else "")]
        if prog.cur_day:
            steps = len(c.days[prog.cur_day].steps) if prog.cur_day in c.days else "?"
            what = "повторяет урок" if replaying(prog) else "проходит урок"
            lines.append(f"Сейчас {what} {prog.cur_day}, шаг {prog.cur_step + 1} из {steps}")
        game_name = names.get(c.name_var)
        lines.append(f"Игра{' «' + html.escape(game_name) + '»' if game_name else ''}: "
                     f"собрано {st.collected} из {st.total} кусочков")
    return "\n".join(lines)


@router.message(Command("admin"))
async def admin_cmd(message: Message, ctx: AppContext) -> None:
    if not ctx.is_admin(message.from_user.id):
        await message.answer("Эта команда только для администратора 🙂")
        return
    ensure(ctx, message)
    text, users = admin_overview(ctx)
    await message.answer(text, reply_markup=ui.admin_kb(users))


@router.callback_query(ui.Menu.filter(F.action == "admin"))
async def admin_menu(cb: CallbackQuery, ctx: AppContext) -> None:
    if not ctx.is_admin(cb.from_user.id):
        await cb.answer("Только для администратора", show_alert=True)
        return
    await cb.answer()
    text, users = admin_overview(ctx)
    await cb.message.answer(text, reply_markup=ui.admin_kb(users))


@router.callback_query(ui.AdminUser.filter())
async def admin_user(cb: CallbackQuery, callback_data: ui.AdminUser, ctx: AppContext) -> None:
    if not ctx.is_admin(cb.from_user.id):
        await cb.answer("Только для администратора", show_alert=True)
        return
    await cb.answer()
    await cb.message.answer(admin_user_text(ctx, callback_data.uid), reply_markup=card_kb(ctx, callback_data.uid))


def card_kb(ctx: AppContext, uid: int):
    u = ctx.db.get_user(uid)
    allowed = None if not u or ctx.is_admin(uid) else ctx.is_allowed(uid, u.username)
    return ui.admin_user_kb(uid, allowed)


@router.callback_query(ui.AccessSet.filter())
async def access_set(cb: CallbackQuery, callback_data: ui.AccessSet, ctx: AppContext, bot: Bot) -> None:
    if not ctx.is_admin(cb.from_user.id):
        await cb.answer("Только для администратора", show_alert=True)
        return
    uid = callback_data.uid
    if ctx.is_admin(uid):
        await cb.answer("Администратора закрыть нельзя 🙂", show_alert=True)
        return
    u = ctx.db.get_user(uid)
    username = u.username if u else None
    if callback_data.on:
        ctx.grant(uid, username, u.name if u else "")
        await cb.answer("✅ Доступ открыт")
        try:  # ученик уже писал боту — скажем ему сразу
            await bot.send_message(uid, "🎉 Тебе открыли доступ к курсу! Нажми /start")
        except TelegramAPIError:
            pass
    else:
        ctx.revoke(uid, username)
        await cb.answer("🔒 Доступ закрыт")
    if u:  # карточка ученика — обновляем на месте
        await cb.message.edit_text(admin_user_text(ctx, uid), reply_markup=card_kb(ctx, uid))
    else:  # сообщение «просится» — отмечаем, что решили
        who = ctx.knocked.get(uid, f"id {uid}")
        mark = "✅ Пустил" if callback_data.on else "🔒 Не пустил"
        await cb.message.edit_text(f"🔔 Просился: <b>{who}</b>, id <code>{uid}</code>\n{mark}",
                                   reply_markup=ui.knock_kb(uid, decided=callback_data.on))


# --- администратор добавляет учеников ---

ADD_HELP = ("➕ <b>Добавить учеников</b>\n\n"
            "• нажми «👤 Выбрать из контактов» внизу — можно сразу нескольких;\n"
            "• или пришли сообщением id или @ник — через запятую, если их много;\n"
            "• или перешли сюда любое сообщение ученика.\n\n"
            "Ещё проще: пусть ученик сам напишет боту — тебе придёт «🔔 Просится» с кнопкой «✅ Пустить».")


def parse_people(text: str) -> tuple[list[tuple[str, str]], list[str]]:
    """«123, @nick» → ([("123", "id"), ("nick", "username")], [непонятные куски])."""
    found, bad = [], []
    for token in re.split(r"[\s,;]+", text.strip()):
        if not token:
            continue
        if token.isdigit():
            found.append((token, "id"))
        elif re.fullmatch(r"@?[A-Za-z][A-Za-z0-9_]{3,31}", token):
            found.append((token.lstrip("@").lower(), "username"))
        else:
            bad.append(token)
    return found, bad


@router.message(Command("add"))
async def add_cmd(message: Message, ctx: AppContext) -> None:
    if not ctx.is_admin(message.from_user.id):
        await message.answer("Эта команда только для администратора 🙂")
        return
    args = (message.text or "").split(maxsplit=1)
    if len(args) > 1:
        await add_people(message, ctx, args[1])
        return
    ctx.adding.add(message.from_user.id)
    await message.answer(ADD_HELP, reply_markup=ui.add_people_kb())


@router.callback_query(ui.Menu.filter(F.action == "add"))
async def add_menu(cb: CallbackQuery, ctx: AppContext) -> None:
    if not ctx.is_admin(cb.from_user.id):
        await cb.answer("Только для администратора", show_alert=True)
        return
    await cb.answer()
    ctx.adding.add(cb.from_user.id)
    await cb.message.answer(ADD_HELP, reply_markup=ui.add_people_kb())


async def add_people(message: Message, ctx: AppContext, text: str) -> None:
    found, bad = parse_people(text)
    today = ctx.today().isoformat()
    for key, _ in found:
        ctx.db.set_access(key, True, "", today)
    await finish_adding(message, ctx, [("@" + k if kind == "username" else k) for k, kind in found], bad)


async def finish_adding(message: Message, ctx: AppContext, added: list[str], bad: list[str]) -> None:
    ctx.adding.discard(message.from_user.id)
    lines = []
    if added:
        lines.append("✅ Добавил: " + ", ".join(html.escape(a) for a in added))
        lines.append("Пусть ученик напишет боту /start — и сразу начнёт учиться.")
    if bad:
        lines.append("🤔 Не понял: " + ", ".join(html.escape(b) for b in bad) +
                     ". Нужен id (только цифры) или @ник.")
    if not lines:
        lines.append("Никого не добавил.")
    await message.answer("\n".join(lines), reply_markup=ReplyKeyboardRemove())
    text, users = admin_overview(ctx)
    await message.answer(text, reply_markup=ui.admin_kb(users))


@router.message(F.users_shared)
async def on_users_shared(message: Message, ctx: AppContext) -> None:
    if not ctx.is_admin(message.from_user.id):
        return
    added = []
    for u in message.users_shared.users:
        name = " ".join(x for x in (u.first_name, u.last_name) if x)
        ctx.grant(u.user_id, u.username, name)
        added.append(f"{name or u.user_id}" + (f" @{u.username}" if u.username else ""))
    await finish_adding(message, ctx, added, [])


# --- текстовые сообщения (в самом конце: команды выше важнее) ---

@router.message(F.forward_origin)
async def on_forward(message: Message, ctx: AppContext, bot: Bot) -> None:
    """Администратор пересылает сообщение ученика, чтобы добавить его; остальным — как обычный текст."""
    if not (ctx.is_admin(message.from_user.id) and message.from_user.id in ctx.adding):
        if message.text:
            await on_text(message, ctx, bot)
        return
    origin = message.forward_origin
    if isinstance(origin, MessageOriginUser):
        u = origin.sender_user
        ctx.grant(u.id, u.username, u.full_name)
        await finish_adding(message, ctx, [u.full_name + (f" @{u.username}" if u.username else "")], [])
    else:
        await message.answer("У этого человека скрыт аккаунт при пересылке 🙈 Пришли его id или @ник "
                             "или попроси его написать боту — придёт «🔔 Просится» с кнопкой «✅ Пустить».")


@router.message(F.text)
async def on_text(message: Message, ctx: AppContext, bot: Bot) -> None:
    if message.from_user.id in ctx.adding and ctx.is_admin(message.from_user.id):
        if message.text.strip().lower() in ("отмена", "❌ отмена"):
            ctx.adding.discard(message.from_user.id)
            await message.answer("Ок, никого не добавляю.", reply_markup=ReplyKeyboardRemove())
            return
        await add_people(message, ctx, message.text)
        return
    user = ensure(ctx, message)
    course, prog = ctx.active(user)
    found = current(ctx, user.id, course.id, prog.cur_day, prog.cur_step) if prog.cur_day else None
    if found and isinstance(found[2], AskStep) and not prog.scratch.get("solved"):
        step = found[2]
        value = game.sanitize_name(message.text, step.max_len)
        if not value:
            await message.answer("Хм, не получилось 🙂 Напиши название буквами или цифрами.")
            return
        await save_answer(bot, ctx, user, prog, course, prog.cur_day, prog.cur_step, step, value)
        return
    await message.answer("Я понимаю кнопки 🙂 Вот меню:")
    await show_menu(message, ctx, user)
