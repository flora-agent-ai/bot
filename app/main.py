"""Запуск бота: python -m app.main"""

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.exceptions import TelegramAPIError
from aiogram.types import BotCommand, BotCommandScopeChat

from . import reminders
from .bot import AppContext, router
from .config import Settings
from .content import load_articles, load_courses
from .db import DB
from .quiz import QuizBank
from .transfer import import_data
from .telegraph import DBState, FileState, Telegraph

log = logging.getLogger(__name__)


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = Settings()
    if not settings.bot_token:
        raise SystemExit("Заполните BOT_TOKEN в файле .env (см. .env.example)")

    courses = load_courses(settings.content_dir)
    articles = load_articles(settings.content_dir)
    db = DB(settings.database_url or settings.data_dir / "luaokurs.db")
    log.info("База: %s", "PostgreSQL" if db.postgres else f"SQLite {settings.data_dir / 'luaokurs.db'}")
    if settings.import_data:
        counts = import_data(db, settings.import_data)
        if counts is None:
            log.info("IMPORT_DATA: база уже не пустая — перенос пропущен (переменную можно удалить)")
        else:
            log.info("IMPORT_DATA: перенесено %s", ", ".join(f"{k} {v}" for k, v in counts.items()))
    quiz = QuizBank(db, courses, settings)
    added = quiz.seed_from_courses()
    for c in courses.values():
        log.info("Курс %s: готовы уроки %s из %s", c.id, sorted(c.days), c.total_days)
    log.info("Статей: %s; в квиз добавлено вопросов из уроков: %s", len(articles), added)
    if not quiz.client:
        log.warning("LLM_API_KEY не задан: квиз берёт только вопросы из уроков")
    else:
        log.info("Квиз: модель %s через %s", settings.llm_model, settings.llm_base_url)
    if not quiz.luau_ok:
        log.warning("luau не найден: ответы сгенерированных вопросов «что выведет» не проверяются")

    ctx = AppContext(settings, db, courses, articles, quiz)
    bot = Bot(settings.bot_token, default=DefaultBotProperties(parse_mode="HTML"))
    dp = Dispatcher(ctx=ctx)
    dp.include_router(router)
    commands = [
        BotCommand(command="start", description="Главное меню"),
        BotCommand(command="quiz", description="Бесконечный квиз"),
        BotCommand(command="read", description="Почитать статьи"),
    ]
    await bot.set_my_commands(commands)
    if settings.admin_id:  # администратору — ещё и /admin
        try:
            await bot.set_my_commands(commands + [BotCommand(command="admin", description="👑 Прогресс учеников"),
                                                  BotCommand(command="add", description="➕ Добавить ученика")],
                                      scope=BotCommandScopeChat(chat_id=settings.admin_id))
        except TelegramAPIError:
            log.warning("ADMIN_ID=%s: администратор ещё не написал боту /start", settings.admin_id)
    if ctx.is_open():
        log.warning("Бот открыт всем: задайте ADMIN_ID в .env")
    else:
        ids, names = settings.allowed
        from_bot = sum(r["allowed"] for r in db.access_rows())
        log.info("Доступ: администратор %s; учеников в .env: %s, добавлено из бота: %s",
                 settings.admin_id or "не задан", len(ids) + len(names), from_bot)

    tasks = [asyncio.create_task(reminders.run(bot, ctx))]
    if settings.telegraph:
        tasks.append(asyncio.create_task(publish_articles(bot, ctx)))
    try:
        await dp.start_polling(bot)
    finally:
        for t in tasks:
            t.cancel()


async def publish_articles(bot: Bot, ctx: AppContext) -> None:
    """Выкладывает статьи на telegra.ph; пока не готово (или если не вышло) — статьи читаются в боте."""
    try:
        me = await bot.me()
        state = DBState(ctx.db)
        legacy = FileState(ctx.settings.data_dir / "telegraph.json")
        if state.load() is None and legacy.load():  # раньше ключ лежал в файле — переносим в базу
            state.save(legacy.load())
        tg = Telegraph(state, ctx.settings.telegraph_author)
        urls = await tg.sync(ctx.articles, f"https://t.me/{me.username}")
        ctx.article_urls.update(urls)
        log.info("Telegraph: опубликовано статей %s из %s", len(urls), len(ctx.articles))
    except Exception:
        log.exception("Telegraph: не получилось опубликовать статьи — они откроются в боте")


if __name__ == "__main__":
    asyncio.run(main())
