"""Бесконечный квиз: вопросы только по пройденным темам.

Банк вопросов общий для всех учеников и делится по уровню max_day (сколько дней пройдено).
Сначала в него попадают вопросы из самих уроков, затем нейросеть досыпает новые,
когда у ученика заканчиваются невиденные. Каждый сгенерированный вопрос проходит проверку:
формат, длины, а у вопросов «что выведет код» ответ сверяется с настоящим luau.
"""

import asyncio
import json
import logging
import random
import re
import time

from openai import AsyncOpenAI

from . import luau
from .config import Settings
from .content import ChoiceStep, Course, PollStep
from .db import DB, Question

log = logging.getLogger(__name__)

BATCH = 6  # вопросов за один запрос к нейросети
LOW_WATER = 3  # когда невиденных меньше — заранее генерируем ещё
COOLDOWN_SEC = 300  # пауза после ошибки (например, исчерпан дневной лимит бесплатной модели)

SYSTEM_PROMPT = """Ты составляешь вопросы викторины по языку Luau (язык скриптов Roblox) для детей 9–14 лет.
Пиши по-русски, коротко, дружелюбно, без сложных терминов.

Строгие правила:
- Используй ТОЛЬКО темы из списка «Пройденные темы». Никаких тем сверх списка.
- Код — настоящий Luau, до 8 строк.
- type "predict": вопрос «Что выведет код?». Только чистый Luau БЕЗ Roblox (никаких game, workspace,
  Instance, Players, task) — этот код запускается вне Roblox для проверки. Код печатает через print
  ровно одну строку, правильный вариант — ТОЧНО этот вывод, символ в символ.
- Темы про Roblox (workspace, Touched, leaderstats и т.п.) — только в вопросах type "concept".
- type "concept": вопрос на понимание, code можно оставить пустым.
- 3 или 4 варианта, каждый до 40 символов, все разные, ровно один правильный.
- Неправильные варианты — типичные детские ошибки, а не ерунда.
- explain — одно-два предложения, почему правильный ответ правильный (до 180 символов).
- Не повторяй вопросы из списка «Уже были».

Ответ — только JSON:
{"questions": [{"type": "predict", "question": "Что выведет код?", "code": "local a = 2\\nprint(a * 3)",
"options": ["6", "23", "5"], "answer": 0, "explain": "2 умножить на 3 — это 6."}]}"""


def validate(raw: dict) -> dict | None:
    """Проверяет один вопрос от модели. Возвращает очищенный вопрос с перемешанными вариантами или None."""
    try:
        q_type = raw.get("type", "concept")
        question = str(raw["question"]).strip()
        code = str(raw.get("code") or "").strip()
        options = [str(o).strip() for o in raw["options"]]
        answer = int(raw["answer"])
        explain = str(raw.get("explain") or "").strip()
    except (KeyError, TypeError, ValueError):
        return None
    if q_type not in ("predict", "concept") or not question or len(question) > 250:
        return None
    if not 3 <= len(options) <= 4 or len(set(options)) != len(options):
        return None
    if any(not o or len(o) > 40 for o in options) or not 0 <= answer < len(options):
        return None
    if len(code) > 400 or code.count("\n") > 9 or len(explain) > 200:
        return None
    if q_type == "predict" and "print" not in code:
        return None
    # Модели любят ставить правильный ответ первым — перемешиваем
    correct = options[answer]
    random.shuffle(options)
    return {"type": q_type, "question": question, "code": code, "options": options,
            "answer": options.index(correct), "explain": explain}


async def check_with_luau(q: dict, luau_bin: str) -> bool:
    """Для «что выведет»: вывод кода должен совпасть с правильным вариантом и ни с каким другим."""
    res = await luau.run_async(q["code"], luau_bin)
    if not res.ok:
        return False
    return [o for o in q["options"] if o == res.output] == [q["options"][q["answer"]]]


class QuizBank:
    """Банк вопросов: у каждого курса свой, внутри курса — по уровням max_day (сколько дней пройдено)."""

    def __init__(self, db: DB, courses: dict[str, Course], settings: Settings):
        self.db = db
        self.courses = courses
        self.settings = settings
        self.client = (AsyncOpenAI(api_key=settings.llm_api_key, base_url=settings.llm_base_url,
                                   timeout=120) if settings.llm_api_key else None)
        self._pause_until = 0.0
        self.luau_ok = luau.available(settings.luau_bin)
        self._locks: dict[tuple[str, int], asyncio.Lock] = {}
        self._tasks: set[asyncio.Task] = set()  # держим ссылки, иначе фоновую задачу может съесть сборщик мусора

    def seed_from_courses(self) -> int:
        """Кладёт в банк вопросы из уроков: квиз работает даже без нейросети."""
        added = 0
        for course in self.courses.values():
            for day in course.days.values():
                for step in day.steps:
                    if isinstance(step, ChoiceStep):
                        q = {"question": step.question, "code": step.code, "numbered": step.numbered,
                             "options": step.options, "answer": step.answer, "explain": step.explain}
                    elif isinstance(step, PollStep):
                        q = {"question": step.question, "code": "", "options": step.options,
                             "answer": step.answer, "explain": step.explain}
                    else:
                        continue
                    if self.db.add_question(q, course.id, day.day, "course", checked=True):
                        added += 1
        return added

    def topics(self, track: str, max_day: int) -> tuple[list[str], list[str]]:
        """(все пройденные темы, темы последнего дня). Темы курса-предшественника тоже считаются пройденными."""
        course = self.courses[track]
        base = []
        if course.requires:
            prev = self.courses[course.requires]
            base = prev.topics_up_to(prev.total_days)
        fresh = course.plan[max_day - 1].topics if 1 <= max_day <= len(course.plan) else []
        return base + course.topics_up_to(max_day), fresh

    async def next_for(self, user_id: int, track: str, day_done: int) -> Question | None:
        if self.db.unseen_count(user_id, track, day_done) == 0:
            await self.generate(track, day_done)  # ученик всё видел — ждём новую порцию
        q = self.db.next_question(user_id, track, day_done)
        if q is None:  # нейросеть недоступна и всё пройдено — начинаем банк по кругу
            self.db.reset_seen(user_id, track)
            q = self.db.next_question(user_id, track, day_done)
        if self.db.unseen_count(user_id, track, day_done) < LOW_WATER:
            task = asyncio.create_task(self.generate(track, day_done))  # про запас, не задерживая ответ
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        return q

    async def generate(self, track: str, max_day: int) -> int:
        """Просит у нейросети порцию вопросов по темам курса до дня max_day. Возвращает, сколько добавлено."""
        if not self.client or time.monotonic() < self._pause_until:
            return 0
        lock = self._locks.setdefault((track, max_day), asyncio.Lock())
        if lock.locked():  # уже генерируем для этого уровня — просто дождёмся
            async with lock:
                return 0
        async with lock:
            try:
                items = await self._ask(track, max_day)
            except Exception as e:
                self._pause_until = time.monotonic() + COOLDOWN_SEC
                log.warning("Нейросеть не дала вопросы (пауза %s с): %s", COOLDOWN_SEC, e)
                return 0
            added = 0
            for raw in items:
                q = validate(raw)
                if not q:
                    continue
                checked = False
                if q["type"] == "predict":
                    if self.luau_ok:
                        if not await check_with_luau(q, self.settings.luau_bin):
                            log.info("Отброшен вопрос с неверным ответом: %s", q["code"])
                            continue
                        checked = True
                    elif self.settings.quiz_require_check:
                        continue
                if self.db.add_question(q, track, max_day, "ai", checked):
                    added += 1
            log.info("Квиз %s: уровень %s, добавлено %s из %s", track, max_day, added, len(items))
            return added

    async def _ask(self, track: str, max_day: int) -> list[dict]:
        topics, fresh = self.topics(track, max_day)
        seen = self.db.recent_questions(track, max_day)
        user = (f"Курс: {self.courses[track].title}\n"
                f"Пройденные темы: {'; '.join(topics)}\n"
                f"Темы последнего дня (спрашивай о них чаще): {'; '.join(fresh)}\n"
                f"Уже были: {json.dumps(seen, ensure_ascii=False)}\n"
                f"Составь {BATCH} новых вопросов: примерно половина predict, половина concept. Верни JSON.")
        resp = await self.client.chat.completions.create(
            model=self.settings.llm_model,
            messages=[{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user}],
            response_format={"type": "json_object"},
            max_tokens=8000,  # у моделей с размышлениями сюда входят и они
            temperature=1.0,
            extra_body=self._extra_body(),
        )
        items = parse_json(resp.choices[0].message.content or "").get("questions", [])
        return items if isinstance(items, list) else []

    def _extra_body(self) -> dict:
        url = self.settings.llm_base_url
        if "deepseek.com" in url:
            return {"thinking": {"type": "disabled"}}
        if "openrouter.ai" in url:
            # Размышления у GLM обязательны и по умолчанию максимальные (медленно) — просим минимум
            body = {"reasoning": {"effort": "low", "exclude": True}}
            if self.settings.fallback_models:
                body["models"] = [self.settings.llm_model, *self.settings.fallback_models]
            return body
        return {}


def parse_json(text: str) -> dict:
    """JSON из ответа модели — даже если она обернула его в ```json … ``` или добавила слова вокруг."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, re.S)
        if not match:
            return {}
        try:
            data = json.loads(match.group(0))
        except json.JSONDecodeError:
            return {}
    return data if isinstance(data, dict) else {}
