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


@pytest.fixture
def ctx(settings, courses) -> AppContext:
    db = DB(settings.data_dir / "test.db")
    quiz = QuizBank(db, courses, settings)
    quiz.seed_from_courses()
    return AppContext(settings, db, courses, load_articles(settings.content_dir), quiz)


@pytest.fixture
def bot_dispatcher(ctx) -> Dispatcher:
    dp = Dispatcher(ctx=ctx)
    dp.include_router(detach_router(router))
    return dp
