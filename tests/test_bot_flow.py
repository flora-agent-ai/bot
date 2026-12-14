"""Ученик проходит курсы в имитации Telegram (aiogram.test)."""

from datetime import timedelta
from types import SimpleNamespace

from aiogram.methods import SendDocument

from app import ui
from app.bot import on_answer, on_done
from app.content import AskStep, AssembleStep, ChoiceStep, PollStep


def last(chat):
    return chat.messages[-1]


async def play_day(bot_user, bot_chat, ctx, track, day, mistakes=True, name="Обби Робо"):
    """Проходит урок как ученик: в вопросах сначала ошибается, в сборке — сразу верно."""
    lesson = ctx.courses[track].days[day]
    await bot_user.click(ui.Menu(action="lesson").pack())
    for idx, step in enumerate(lesson.steps):
        if isinstance(step, ChoiceStep):
            if mistakes:
                wrong = (step.answer + 1) % len(step.options)
                await bot_user.click(ui.Answer(t=track, day=day, step=idx, opt=wrong).pack())
            await bot_user.click(ui.Answer(t=track, day=day, step=idx, opt=step.answer).pack())
        elif isinstance(step, AssembleStep):
            order = ui.assemble_order(step, track, day, idx)
            for piece in step.pieces:
                await bot_user.click(ui.Piece(t=track, day=day, step=idx, idx=order.index(piece)).pack())
        elif isinstance(step, PollStep):
            poll = last(bot_chat).poll
            assert poll.type == "quiz" and not poll.is_anonymous
            await bot_user.vote(poll.id, [step.answer])
        elif isinstance(step, AskStep):
            await bot_user.send(name)
        await bot_user.click(ui.Done(t=track, day=day, step=idx).pack())


async def play_course(bot_user, bot_chat, ctx, track, name):
    for day in sorted(ctx.courses[track].days):
        await play_day(bot_user, bot_chat, ctx, track, day, mistakes=False, name=name)


async def test_full_day_one(bot_user, bot_chat, ctx):
    await bot_user.send("/start")
    assert "Обби" in last(bot_chat).text
    await play_day(bot_user, bot_chat, ctx, "obby", 1)

    uid = bot_user.user.id
    user, prog = ctx.db.get_user(uid), ctx.db.get_progress(uid, "obby")
    assert prog.day_done == 1 and prog.cur_day is None
    assert "День 1 пройден" in last(bot_chat).text
    steps = ctx.courses["obby"].days[1].steps
    choices = sum(isinstance(s, ChoiceStep) for s in steps)
    first_try = sum(isinstance(s, (AssembleStep, PollStep)) for s in steps)
    # Вопросы с вариантами — со второй попытки (+5), сборка и викторина — с первой (+10)
    assert user.xp == choices * 5 + first_try * 10 + 20
    assert user.streak == 1
    assert ctx.db.get_vars(uid) == {"game_name": "Обби Робо"}
    parts = ctx.db.get_parts(uid, "obby")
    assert len(parts) == 1 and 'Rules.gameName = "Обби Робо"' in next(iter(parts.values()))[1]
    assert ctx.availability(prog).reason == "tomorrow"  # второй урок сегодня закрыт


async def test_whole_obby_gives_game_and_unlocks_tycoon(bot_env, bot_user, bot_chat, ctx):
    ctx.settings.unlock_all = True
    await bot_user.send("/start")
    await play_course(bot_user, bot_chat, ctx, "obby", "Обби Робо")
    assert ctx.db.get_progress(bot_user.user.id, "obby").day_done == 7
    sent = bot_env.calls.all(SendDocument)
    assert len(sent) == 1 and sent[0].document.filename == "Обби_Робо.rbxlx"
    xml = sent[0].document.data.decode()
    assert "Rules.gameName = &quot;Обби Робо&quot;" in xml or 'Rules.gameName = "Обби Робо"' in xml
    assert any("Открылся новый курс" in (m.text or "") for m in bot_chat.messages[-4:])
    assert "Publish to Roblox" in last(bot_chat).text

    # «Моя игра» показывает 7 из 7 и даёт скачать ещё раз
    await bot_user.click(ui.Menu(action="game").pack())
    assert "7 из 7" in last(bot_chat).text
    await bot_user.click(ui.Menu(action="download").pack())
    assert len(bot_env.calls.all(SendDocument)) == 2


async def test_tycoon_locked_until_obby_done(bot_user, bot_chat, ctx):
    uid = bot_user.user.id
    await bot_user.send("/start")
    await bot_user.click(ui.Menu(action="courses").pack())
    assert "🏭" in last(bot_chat).text and "🔒" in str(last(bot_chat).reply_markup)
    await bot_user.click(ui.Track(t="tycoon").pack())
    assert ctx.db.get_user(uid).track == "obby"  # не пустило

    ctx.db.update_progress(uid, "obby", day_done=7)
    await bot_user.click(ui.Track(t="tycoon").pack())
    assert ctx.db.get_user(uid).track == "tycoon"
    assert "Тайкон" in last(bot_chat).text and "Урок 1" in str(last(bot_chat).reply_markup)


async def test_whole_tycoon_course(bot_env, bot_user, bot_chat, ctx):
    ctx.settings.unlock_all = True
    uid = bot_user.user.id
    await bot_user.send("/start")
    await bot_user.click(ui.Menu(action="courses").pack())
    await bot_user.click(ui.Track(t="tycoon").pack())
    await play_course(bot_user, bot_chat, ctx, "tycoon", "Империя Робо")

    assert ctx.db.get_progress(uid, "tycoon").day_done == 5
    assert ctx.db.get_progress(uid, "obby").day_done == 0  # прогресс курсов не смешивается
    assert ctx.db.get_vars(uid)["tycoon_name"] == "Империя Робо"
    sent = bot_env.calls.all(SendDocument)
    assert len(sent) == 1 and sent[0].document.filename == "Империя_Робо.rbxlx"
    xml = sent[0].document.data.decode()
    assert "Империя Робо" in xml and "ClaimPad" in xml and "Ракета" in xml
    assert "Tycoon, Shop, Money" in last(bot_chat).text


async def _record(store, args, kwargs):
    store.append(args[0] if args else kwargs.get("text", ""))


async def test_cannot_skip_question_or_reuse_old_buttons(bot_user, bot_chat, ctx):
    uid = bot_user.user.id
    steps = ctx.courses["obby"].days[1].steps
    idx = next(i for i, s in enumerate(steps) if isinstance(s, ChoiceStep))
    step = steps[idx]
    await bot_user.send("/start")
    ctx.db.update_progress(uid, "obby", cur_day=1, cur_step=idx, scratch={})
    await bot_user.click(ui.Menu(action="lesson").pack())

    # «Дальше» на нерешённом вопросе не двигает урок (кнопки нет — шлём данные напрямую)
    answers = []
    fake = SimpleNamespace(from_user=SimpleNamespace(id=uid), message=None,
                           answer=lambda *a, **k: _record(answers, a, k))
    await on_done(fake, ui.Done(t="obby", day=1, step=idx), ctx, bot=None)
    assert ctx.db.get_progress(uid, "obby").cur_step == idx
    assert "Сначала ответь" in answers[0]

    await bot_user.click(ui.Answer(t="obby", day=1, step=idx, opt=step.answer).pack())
    await bot_user.click(ui.Done(t="obby", day=1, step=idx).pack())
    assert ctx.db.get_progress(uid, "obby").cur_step == idx + 1

    # Ответ по старому вопросу уже не начисляет опыт
    xp = ctx.db.get_user(uid).xp
    answers.clear()
    await on_answer(fake, ui.Answer(t="obby", day=1, step=idx, opt=step.answer), ctx, bot=None)
    assert ctx.db.get_user(uid).xp == xp and "уже позади" in answers[0]


async def test_assemble_wrong_order_resets(bot_user, bot_chat, ctx):
    uid = bot_user.user.id
    lesson = ctx.courses["obby"].days[1]
    idx = next(i for i, s in enumerate(lesson.steps) if isinstance(s, AssembleStep))
    step = lesson.steps[idx]
    await bot_user.send("/start")
    ctx.db.update_progress(uid, "obby", cur_day=1, cur_step=idx, scratch={})
    await bot_user.click(ui.Menu(action="lesson").pack())
    order = ui.assemble_order(step, "obby", 1, idx)
    for piece in reversed(step.pieces):
        await bot_user.click(ui.Piece(t="obby", day=1, step=idx, idx=order.index(piece)).pack())
    prog = ctx.db.get_progress(uid, "obby")
    assert prog.scratch["picked"] == [] and prog.scratch["attempts"] == 1
    assert "Не тот порядок" in last(bot_chat).text


async def test_game_name_is_sanitized(bot_user, bot_chat, ctx):
    uid = bot_user.user.id
    lesson = ctx.courses["obby"].days[1]
    idx = next(i for i, s in enumerate(lesson.steps) if isinstance(s, AskStep))
    await bot_user.send("/start")
    ctx.db.update_progress(uid, "obby", cur_day=1, cur_step=idx, scratch={})
    await bot_user.send('Мой "взлом" \\ ]]')
    assert ctx.db.get_vars(uid)["game_name"] == "Мой взлом"


async def test_text_outside_ask_shows_menu(bot_user, bot_chat, ctx):
    await bot_user.send("/start")
    await bot_user.send("привет")
    assert "Обби" in last(bot_chat).text


async def test_articles_as_channel_posts(bot_env, bot_user, bot_chat, ctx):
    from aiogram.methods import SendPhoto
    await bot_user.send("/start")
    await bot_user.click(ui.Read(a="").pack())
    assert "Почитать" in last(bot_chat).text
    article = ctx.articles[0]
    n = len(article.pages)

    # Из списка — пост с обложкой: заголовок, анонс, время чтения и кнопка «Читать»
    await bot_user.click(ui.Read(a=article.id, page=0).pack())
    post = last(bot_chat)
    assert post.photo and article.title in post.caption and article.teaser[:30] in post.caption
    assert len(bot_env.calls.all(SendPhoto)) == 1
    read_btn = post.reply_markup.inline_keyboard[0][0]
    assert read_btn.text == "📖 Читать" and read_btn.callback_data == ui.Read(a=article.id, page=1).pack()

    # «Читать» — страницы новым сообщением под постом, дальше листаются в нём же
    await bot_user.click(read_btn)
    page = last(bot_chat)
    assert f"1/{n}" in page.text and "◀️" not in str(page.reply_markup)
    count = len(bot_chat.messages)
    await bot_user.click(ui.Read(a=article.id, page=2).pack())
    assert f"2/{n}" in bot_chat.find_message(page.message_id).text
    await bot_user.click(ui.Read(a=article.id, page=1).pack())
    assert f"1/{n}" in bot_chat.find_message(page.message_id).text
    assert len(bot_chat.messages) == count

    # Обложка второй раз не загружается — Telegram помнит её по file_id
    await bot_user.click(ui.Read(a="").pack())
    await bot_user.click(ui.Read(a=article.id, page=0).pack())
    assert isinstance(bot_env.calls.all(SendPhoto)[-1].photo, str)


async def test_article_post_opens_telegraph(bot_user, bot_chat, ctx):
    article = ctx.articles[0]
    url = "https://telegra.ph/Tvoya-pervaya-igra-12-14"
    ctx.article_urls[article.id] = url
    await bot_user.send("/read")
    await bot_user.click(ui.Read(a=article.id, page=0).pack())
    read_btn = last(bot_chat).reply_markup.inline_keyboard[0][0]
    assert read_btn.text == "📖 Читать" and read_btn.url == url


async def test_article_without_cover_is_text_post(bot_env, bot_user, bot_chat, ctx):
    from aiogram.methods import SendMessage
    ctx.articles[0] = ctx.articles[0].model_copy(update={"cover": ""})
    article = ctx.articles[0]
    ctx.article_urls[article.id] = "https://telegra.ph/x"
    await bot_user.send("/read")
    await bot_user.click(ui.Read(a=article.id, page=0).pack())
    assert article.title in last(bot_chat).text
    assert bot_env.calls.all(SendMessage)[-1].link_preview_options.url == "https://telegra.ph/x"


async def test_replay_lesson_gives_no_xp_and_keeps_schedule(bot_user, bot_chat, ctx):
    uid = bot_user.user.id
    await bot_user.send("/start")
    await play_day(bot_user, bot_chat, ctx, "obby", 1, mistakes=False)
    before_user, before = ctx.db.get_user(uid), ctx.db.get_progress(uid, "obby")

    await bot_user.click(ui.Menu(action="replay").pack())
    assert "Какой урок повторить" in last(bot_chat).text
    await bot_user.click(ui.Replay(t="obby", day=1).pack())
    assert ctx.db.get_progress(uid, "obby").cur_day == 1
    await play_day(bot_user, bot_chat, ctx, "obby", 1, mistakes=False, name="Новое имя")

    after = ctx.db.get_progress(uid, "obby")
    assert "повторён" in last(bot_chat).text
    assert ctx.db.get_user(uid).xp == before_user.xp  # за повтор опыт не дают
    assert (after.day_done, after.day_done_on, after.cur_day) == (1, before.day_done_on, None)
    assert ctx.availability(after).reason == "tomorrow"  # урок 2 по-прежнему завтра
    assert ctx.db.get_vars(uid)["game_name"] == "Новое имя"  # а название игры можно поменять


async def test_replay_rules(bot_user, bot_chat, ctx):
    uid = bot_user.user.id
    await bot_user.send("/start")
    ctx.db.update_progress(uid, "obby", day_done=1, cur_day=2, cur_step=3)
    await bot_user.send("/menu")  # меню с кнопкой «Повторить» появляется после первого урока
    await bot_user.click(ui.Menu(action="replay").pack())
    replay_kb = str(last(bot_chat).reply_markup)
    assert "rp:obby:1" in replay_kb and "rp:obby:2" not in replay_kb  # только пройденные уроки
    await bot_user.click(ui.Replay(t="obby", day=1).pack())  # идёт новый урок 2 — не даём бросить
    assert ctx.db.get_progress(uid, "obby").cur_day == 2


async def test_quiz_after_first_day(bot_user, bot_chat, ctx):
    uid = bot_user.user.id
    await bot_user.send("/quiz")
    assert "откроется после первого урока" in last(bot_chat).text

    yesterday = (ctx.today() - timedelta(days=1)).isoformat()
    ctx.db.update_progress(uid, "obby", day_done=1, day_done_on=yesterday)
    await bot_user.send("/quiz")
    q = ctx.db.get_question(ctx.db.get_user(uid).quiz_qid)
    assert q.track == "obby"
    await bot_user.click(ui.QuizAnswer(qid=q.id, opt=q.answer).pack())
    user = ctx.db.get_user(uid)
    assert user.quiz_combo == 1 and user.quiz_qid is None
    assert last(bot_chat).text.startswith("✅")

    await bot_user.click(ui.Menu(action="quiz").pack())
    q2 = ctx.db.get_question(ctx.db.get_user(uid).quiz_qid)
    assert q2.id != q.id
    await bot_user.click(ui.QuizAnswer(qid=q2.id, opt=(q2.answer + 1) % len(q2.options)).pack())
    assert ctx.db.get_user(uid).quiz_combo == 0
    assert "Правильный ответ" in last(bot_chat).text


async def test_reminder_sent_once(bot_env, bot_user, bot_chat, ctx):
    from app import reminders
    await bot_user.send("/start")
    ctx.db.update_user(bot_user.user.id, remind_hour=0, last_active=None)
    count = len(bot_chat.messages)
    await reminders.tick(bot_env.bot, ctx)
    assert "Урок 1 открыт" in last(bot_chat).text
    await reminders.tick(bot_env.bot, ctx)
    assert len(bot_chat.messages) == count + 1
