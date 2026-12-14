import json
from types import SimpleNamespace

import pytest

from app import quiz
from app.quiz import QuizBank, validate

GOOD = {"type": "predict", "question": "Что выведет код?", "code": "local a = 2\nprint(a * 3)",
        "options": ["6", "23", "5"], "answer": 0, "explain": "2 × 3 = 6."}


def test_validate_shuffles_but_keeps_correct_answer():
    for _ in range(20):
        q = validate(GOOD)
        assert q["options"][q["answer"]] == "6"


@pytest.mark.parametrize("bad", [
    {**GOOD, "answer": 5},
    {**GOOD, "options": ["6", "6", "5"]},
    {**GOOD, "options": ["6"]},
    {**GOOD, "type": "essay"},
    {**GOOD, "code": "local a = 2"},  # predict без print
    {**GOOD, "options": ["6", "x" * 41, "5"]},
    {"question": "без вариантов"},
])
def test_validate_rejects_bad_questions(bad):
    assert validate(bad) is None


def test_course_questions_are_seeded(ctx):
    assert ctx.db.unseen_count(1, "obby", 1) >= 5
    assert ctx.db.unseen_count(1, "tycoon", 1) >= 3
    assert ctx.quiz.seed_from_courses() == 0  # повторный запуск не плодит дубли


def test_tycoon_topics_include_obby(ctx):
    topics, fresh = ctx.quiz.topics("tycoon", 2)
    assert "print" in topics and "if then else end" in topics  # всё из Обби
    assert "таблица зданий" in topics and "поиск в списке циклом" not in topics  # Тайкон до 2-го дня
    assert fresh == ctx.courses["tycoon"].plan[1].topics


class FakeLLM:
    def __init__(self, questions):
        self.questions = questions
        self.prompts = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    async def create(self, **kwargs):
        self.prompts.append(kwargs["messages"][1]["content"])
        content = json.dumps({"questions": self.questions}, ensure_ascii=False)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])


async def test_generate_keeps_only_verified(ctx, monkeypatch):
    wrong = {**GOOD, "question": "А это?", "code": "print(1 + 1)", "options": ["3", "2", "11"], "answer": 0}
    concept = {"type": "concept", "question": "Чем создают переменную?", "code": "",
               "options": ["local", "var", "let"], "answer": 0, "explain": "Словом local."}
    ctx.quiz.client = FakeLLM([GOOD, wrong, concept, {"type": "predict"}])
    ctx.quiz.luau_ok = True

    async def fake_check(q, _bin):  # вместо настоящего luau: «выводит» то, что знаем
        return q["options"][q["answer"]] == {"local a = 2\nprint(a * 3)": "6", "print(1 + 1)": "2"}[q["code"]]

    monkeypatch.setattr(quiz, "check_with_luau", fake_check)
    assert await ctx.quiz.generate("obby", 1) == 2  # GOOD и concept; wrong и битый отброшены
    assert ctx.db.unseen_count(1, "obby", 1) > ctx.db.unseen_count(1, "tycoon", 1)
    assert "Пройденные темы" in ctx.quiz.client.prompts[0]
    assert "if then else end" not in ctx.quiz.client.prompts[0]  # темы второго дня не просим


async def test_quiz_cycles_when_bank_is_exhausted(ctx):
    seen = set()
    for _ in range(ctx.db.unseen_count(1, "obby", 1)):
        q = await ctx.quiz.next_for(1, "obby", 1)
        assert q.track == "obby" and q.max_day <= 1
        ctx.db.mark_seen(1, q.id)
        seen.add(q.id)
    assert ctx.db.unseen_count(1, "obby", 1) == 0
    q = await ctx.quiz.next_for(1, "obby", 1)  # без нейросети начинаем по кругу
    assert q.id in seen


@pytest.mark.parametrize("text", [
    '{"questions": [1]}',
    '```json\n{"questions": [1]}\n```',
    'Вот вопросы:\n{"questions": [1]}\nУдачи!',
])
def test_parse_json_tolerates_wrapping(text):
    assert quiz.parse_json(text) == {"questions": [1]}


def test_parse_json_garbage():
    assert quiz.parse_json("не JSON") == {}
    assert quiz.parse_json("[1, 2]") == {}


def test_request_params_per_provider(ctx):
    s = ctx.settings
    assert s.llm_base_url.startswith("https://openrouter.ai")
    body = ctx.quiz._extra_body()
    assert body["models"][0] == s.llm_model
    assert all(m.endswith(":free") or m == "openrouter/free" for m in body["models"])  # только бесплатные
    s.llm_base_url = "https://api.deepseek.com"
    assert ctx.quiz._extra_body() == {"thinking": {"type": "disabled"}}


async def test_pause_after_error(ctx):
    class Broken:
        chat = SimpleNamespace(completions=SimpleNamespace(create=None))

    async def boom(**_):
        raise RuntimeError("429 rate limit")

    ctx.quiz.client = Broken()
    ctx.quiz.client.chat.completions.create = boom
    assert await ctx.quiz.generate("obby", 1) == 0
    calls = []

    async def counting(**kw):
        calls.append(kw)
        raise RuntimeError("не должно вызываться")

    ctx.quiz.client.chat.completions.create = counting
    assert await ctx.quiz.generate("obby", 1) == 0
    assert calls == []  # во время паузы запросов нет
