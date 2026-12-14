from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore",
                                      env_ignore_empty=True)

    bot_token: str = ""

    # Доступ. ADMIN_ID — Telegram id администратора: видит прогресс учеников (/admin) и узнаёт,
    # кто просится в бота. ALLOWED_USERS — кому можно учиться: id или @username через запятую.
    # Оба пустые — бот открыт всем.
    admin_id: int = 0
    allowed_users: str = ""

    # Нейросеть для вопросов бесконечного квиза. Любой API, совместимый с OpenAI:
    # по умолчанию бесплатные модели OpenRouter, можно и напрямую DeepSeek (https://api.deepseek.com).
    llm_api_key: str = ""
    llm_base_url: str = "https://openrouter.ai/api/v1"
    llm_model: str = "z-ai/glm-5.3:free"
    # Запасные модели OpenRouter через запятую: если основная перегружена. Только :free — чтобы не платить.
    llm_fallback_models: str = "google/gemma-4-31b-it:free,openrouter/free"

    # Интерпретатор Luau: им проверяются ответы на вопросы «что выведет код»
    luau_bin: str = "luau"
    # True — сгенерированный вопрос с кодом без проверки через luau не попадёт в квиз
    quiz_require_check: bool = False

    timezone: str = "Europe/Moscow"
    default_remind_hour: int = 17  # после школы

    # Статьи «Почитать» на telegra.ph — открываются «мгновенным просмотром», как в каналах.
    # Страницы публичные и не удаляются. Без этого статья открывается прямо в боте.
    telegraph: bool = False
    telegraph_author: str = "Курс Luau 🎮"

    # Для отладки: открыть все дни сразу, без ожидания следующего дня
    unlock_all: bool = False

    # База. Пусто — файл SQLite в data_dir (для компьютера). На сервере — PostgreSQL:
    # DATABASE_URL=postgresql://user:password@host:5432/db (Relaxdev задаёт его сам при создании базы).
    database_url: str = ""
    # Перенос учеников с компьютера: строка из `python -m app.transfer export`; грузится только в пустую базу
    import_data: str = ""

    data_dir: Path = Path("data")
    content_dir: Path = Path("content")

    @property
    def allowed(self) -> tuple[set[int], set[str]]:
        """(id, username без @ в нижнем регистре) из ALLOWED_USERS."""
        ids, names = set(), set()
        for item in self.allowed_users.replace(";", ",").split(","):
            item = item.strip()
            if item.lstrip("-").isdigit():
                ids.add(int(item))
            elif item:
                names.add(item.lstrip("@").lower())
        return ids, names

    def is_open(self) -> bool:
        return not self.admin_id and not self.allowed_users.strip()

    def is_allowed(self, user_id: int, username: str | None = None) -> bool:
        if self.is_open() or user_id == self.admin_id:
            return True
        ids, names = self.allowed
        return user_id in ids or bool(username) and username.lower() in names

    @property
    def fallback_models(self) -> list[str]:
        return [m.strip() for m in self.llm_fallback_models.split(",") if m.strip()]

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)
