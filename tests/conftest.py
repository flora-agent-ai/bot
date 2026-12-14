import os
from pathlib import Path

import pytest
from aiogram import Dispatcher
from aiogram.test import detach_router

from app.bot import AppContext, router
from app.config import Settings
from app.content import load_articles, load_courses
from app.db import DB
from app.quiz import QuizBank

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(_env_file=None, bot_token="test", llm_api_key="", data_dir=tmp_path,
                    content_dir=ROOT / "content")


@pytest.fixture
def courses(settings):
    return load_courses(settings.content_dir)


@pytest.fixture
def course(courses):
    return courses["obby"]


def fresh_db(tmp_dir: Path) -> DB:
    """SQLite в папке теста или, если задан TEST_DATABASE_URL, чистый PostgreSQL."""
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        return DB(tmp_dir / "test.db")
    import psycopg
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
    return DB(url)


@pytest.fixture
def ctx(settings, courses) -> AppContext:
    db = fresh_db(settings.data_dir)
    quiz = QuizBank(db, courses, settings)
    quiz.seed_from_courses()
    return AppContext(settings, db, courses, load_articles(settings.content_dir), quiz)


@pytest.fixture
def bot_dispatcher(ctx) -> Dispatcher:
    dp = Dispatcher(ctx=ctx)
    dp.include_router(detach_router(router))
    return dp
