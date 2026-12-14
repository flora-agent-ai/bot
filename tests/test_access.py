"""Доступ только ученикам из ALLOWED_USERS и администратору; администратор видит прогресс."""

import pytest
from aiogram.methods import SendMessage
from aiogram.test.blueprint import default_blueprint

from app import ui


ADMIN = 777


@pytest.fixture
def bot_blueprint():
    """Тестовый мир: ученик (первый чат) и администратор со своим личным чатом."""
    bp = default_blueprint()
    bp.add_private_chat(bp.add_user("Админ", id=ADMIN))
    return bp


def last(chat):
    return chat.messages[-1]


async def test_stranger_is_stopped_and_admin_is_told(bot_env, bot_user, bot_chat, ctx):
    ctx.settings.admin_id = ADMIN
    ctx.settings.allowed_users = "5555, @someone_else"
    await bot_user.send("/start")
    assert "закрытый курс" in last(bot_chat).text and str(bot_user.user.id) in last(bot_chat).text
    assert ctx.db.get_user(bot_user.user.id) is None  # в базу чужих не пишем
    knocks = [c for c in bot_env.calls.all(SendMessage) if c.chat_id == ADMIN]
    assert len(knocks) == 1 and str(bot_user.user.id) in knocks[0].text
    await bot_user.send("привет")
    assert len([c for c in bot_env.calls.all(SendMessage) if c.chat_id == ADMIN]) == 1  # сказали один раз


async def test_access_revoked_buttons_stop_working(bot_user, bot_chat, ctx):
    await bot_user.send("/start")  # пока бот открыт всем
    ctx.settings.allowed_users = "5555"
    count = len(bot_chat.messages)
    await bot_user.click(ui.Menu(action="progress").pack())
    assert len(bot_chat.messages) == count


async def test_allowed_by_id_or_username(bot_user, bot_chat, ctx):
    ctx.settings.allowed_users = str(bot_user.user.id)
    await bot_user.send("/start")
    assert "Обби" in last(bot_chat).text
    ctx.settings.allowed_users = "@" + bot_user.user.username.upper()
    await bot_user.send("/menu")
    assert "Обби" in last(bot_chat).text
    assert ctx.db.get_user(bot_user.user.id).username == bot_user.user.username


async def test_admin_sees_progress(bot_user, bot_chat, ctx):
    uid = bot_user.user.id
    ctx.settings.admin_id = uid
    ctx.settings.allowed_users = "42"
    kid = ctx.db.ensure_user(42, "Аня", 17, "anya")
    ctx.db.update_user(42, xp=150, streak=3, last_active="2026-12-13")
    ctx.db.update_progress(42, "obby", day_done=3, cur_day=4, cur_step=2)
    ctx.db.set_var(42, "game_name", "Лавовый замок")

    await bot_user.send("/start")
    assert "👑 Ученики" in str(last(bot_chat).reply_markup)
    await bot_user.click(ui.Menu(action="admin").pack())
    text = last(bot_chat).text
    assert "Аня" in text and "@anya" in text and "3/7" in text and "150 XP" in text and "13.12.2026" in text

    await bot_user.click(ui.AdminUser(uid=kid.id).pack())
    card = last(bot_chat).text
    assert "🟩🟩🟩⬜" in card and "проходит урок 4, шаг 3" in card and "Лавовый замок" in card


async def test_not_admin_cannot_open_panel(bot_user, bot_chat, ctx):
    ctx.settings.admin_id = ADMIN
    ctx.settings.allowed_users = str(bot_user.user.id)
    await bot_user.send("/admin")
    assert "только для администратора" in last(bot_chat).text
    await bot_user.send("/start")
    assert "👑" not in str(last(bot_chat).reply_markup)


# --- администратор пускает и закрывает учеников прямо из бота ---

def admin_ctx(ctx, bot_env):
    ctx.settings.admin_id = ADMIN
    ctx.settings.allowed_users = ""
    admin = bot_env.user(ADMIN)
    return admin, admin.chat


async def test_admin_lets_in_from_knock(bot_env, bot_user, bot_chat, ctx):
    admin, admin_chat = admin_ctx(ctx, bot_env)
    await bot_user.send("/start")
    assert "закрытый курс" in last(bot_chat).text
    knock = last(admin_chat)
    assert "Просится" in knock.text and "✅ Пустить" in str(knock.reply_markup)

    await admin.click(ui.AccessSet(uid=bot_user.user.id, on=True).pack())
    assert "✅ Пустил" in last(admin_chat).text
    assert "открыли доступ" in last(bot_chat).text  # ученик сразу узнал
    await bot_user.send("/start")
    assert "Обби" in last(bot_chat).text

    await admin.click(ui.AccessSet(uid=bot_user.user.id, on=False).pack())  # «↩️ Передумал — закрыть»
    await bot_user.send("/start")
    assert "закрытый курс" in last(bot_chat).text


async def test_admin_adds_by_id_and_nick(bot_env, bot_user, bot_chat, ctx):
    admin, admin_chat = admin_ctx(ctx, bot_env)
    await admin.send("/start")
    await admin.click(ui.Menu(action="admin").pack())
    await admin.click(ui.Menu(action="add").pack())
    assert "Добавить учеников" in last(admin_chat).text
    kb = bot_env.calls.all(SendMessage)[-1].reply_markup  # кнопка «выбрать из контактов» внизу экрана
    assert kb.keyboard[0][0].request_users.max_quantity == 10

    await admin.send(f"{bot_user.user.id}, @Some_Kid, ой!")
    texts = "\n".join(m.text or "" for m in admin_chat.messages[-2:])
    assert "Добавил" in texts and "@some_kid" in texts and "Не понял: ой!" in texts
    assert "some_kid" in texts  # ждёт первого захода — видно в списке
    await bot_user.send("/start")
    assert "Обби" in last(bot_chat).text

    await admin.send("123456")  # режим добавления закончился — обычный текст
    assert ctx.db.access_state(123456, None) is None


async def test_admin_adds_from_contacts_and_forward(bot_env, bot_user, bot_chat, ctx):
    from aiogram.types import MessageOriginUser, SharedUser, User, UsersShared
    admin, admin_chat = admin_ctx(ctx, bot_env)
    await admin.send("/add")
    await admin.send(fields={"users_shared": UsersShared(request_id=1, users=[
        SharedUser(user_id=bot_user.user.id, first_name="Аня", username="anya"),
        SharedUser(user_id=31337, first_name="Боря")])})
    assert "Аня @anya" in admin_chat.messages[-2].text and "Боря" in admin_chat.messages[-2].text
    assert ctx.is_allowed(31337) and ctx.is_allowed(bot_user.user.id)

    await admin.send("/add")
    kid = User(id=4242, is_bot=False, first_name="Вика", username="vika")
    await admin.send("привет", fields={"forward_origin": MessageOriginUser(date=0, sender_user=kid)})
    assert ctx.is_allowed(4242, "vika") and "Вика @vika" in admin_chat.messages[-2].text


async def test_admin_closes_access_from_card(bot_env, bot_user, bot_chat, ctx):
    admin, admin_chat = admin_ctx(ctx, bot_env)
    ctx.grant(bot_user.user.id, None)
    await bot_user.send("/start")
    await admin.send("/admin")
    await admin.click(ui.AdminUser(uid=bot_user.user.id).pack())
    assert "🔒 Закрыть доступ" in str(last(admin_chat).reply_markup)
    await admin.click(ui.AccessSet(uid=bot_user.user.id, on=False).pack())
    assert "Доступ: 🔒 нет" in last(admin_chat).text and "✅ Открыть доступ" in str(last(admin_chat).reply_markup)
    count = len(bot_chat.messages)
    await bot_user.click(ui.Menu(action="progress").pack())  # старые кнопки ученика больше не работают
    assert len(bot_chat.messages) == count


async def test_env_list_can_be_overridden_from_bot(ctx):
    ctx.settings.admin_id = ADMIN
    ctx.settings.allowed_users = "555"
    assert ctx.is_allowed(555)
    ctx.revoke(555, None)
    assert not ctx.is_allowed(555)  # «Закрыть» из бота сильнее, чем .env
    assert ctx.is_allowed(ADMIN)


async def test_only_admin_manages_access(bot_user, bot_chat, ctx):
    from types import SimpleNamespace
    from app.bot import access_set
    ctx.settings.admin_id = ADMIN
    ctx.settings.allowed_users = str(bot_user.user.id)
    answers = []

    async def answer(*a, **k):
        answers.append(a[0] if a else k.get("text"))

    cb = SimpleNamespace(from_user=SimpleNamespace(id=bot_user.user.id), answer=answer, message=None)
    await access_set(cb, ui.AccessSet(uid=999, on=True), ctx, bot=None)
    assert "Только для администратора" in answers[0] and not ctx.is_allowed(999)
    await bot_user.send("/add 999")
    assert "только для администратора" in last(bot_chat).text and not ctx.is_allowed(999)
