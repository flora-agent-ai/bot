"""Публикация статей на telegra.ph — с подставным API, в интернет ничего не уходит."""

import json

from app.content import Article, Page
from app.telegraph import Telegraph, TelegraphError, article_nodes


class FakeTelegraph:
    def __init__(self):
        self.calls = []
        self.fail = set()
        self.uploads = []

    async def upload(self, data, filename):
        self.uploads.append(filename)
        return f"https://telegra.ph/file/{filename}"

    async def __call__(self, method, params):
        self.calls.append((method, params))
        if method == "createAccount":
            return {"access_token": "tok"}
        title = params["title"]
        if title in self.fail:
            raise TelegraphError("FLOOD_WAIT_5")
        path = method.split("/", 1)[1] if method.startswith("editPage/") else f"p{len(self.calls)}"
        return {"path": path, "url": f"https://telegra.ph/{path}"}


def test_nodes_keep_formatting():
    a = Article(id="t", title="T", pages=[
        Page(text="**Жирный** и `код`\nвторая строка\n\nСписок:\n• раз\n• **два**", code="print(1)\n")])
    nodes = article_nodes(a, "https://t.me/bot")
    assert nodes[0] == {"tag": "p", "children": [
        {"tag": "b", "children": ["Жирный"]}, " и ", {"tag": "code", "children": ["код"]},
        {"tag": "br"}, "вторая строка"]}
    assert nodes[1] == {"tag": "p", "children": ["Список:"]}
    assert nodes[2] == {"tag": "ul", "children": [
        {"tag": "li", "children": ["раз"]}, {"tag": "li", "children": [{"tag": "b", "children": ["два"]}]}]}
    assert nodes[3] == {"tag": "pre", "children": ["print(1)"]}
    assert nodes[-1]["children"][1]["attrs"] == {"href": "https://t.me/bot"}


def test_real_articles_fit_telegraph(ctx):
    allowed = {"p", "b", "code", "br", "ul", "li", "pre", "hr", "a", "figure", "img"}

    def tags(nodes):
        for n in nodes:
            if isinstance(n, dict):
                yield n["tag"]
                yield from tags(n.get("children", []))

    for a in ctx.articles:
        nodes = article_nodes(a, "https://t.me/bot", "https://telegra.ph/file/x.png")
        assert set(tags(nodes)) <= allowed and nodes[0]["tag"] == "figure"
        assert len(json.dumps(nodes, ensure_ascii=False).encode()) < 64 * 1024
        assert a.teaser and a.cover and 1 <= a.minutes() <= 10


async def test_sync_publishes_once_and_edits_changes(tmp_path, ctx):
    fake = FakeTelegraph()
    tg = Telegraph(tmp_path / "telegraph.json", "Курс", call=fake, upload=fake.upload)
    urls = await tg.sync(ctx.articles)
    assert set(urls) == {a.id for a in ctx.articles}
    assert [m for m, _ in fake.calls].count("createPage") == len(ctx.articles)
    assert sorted(fake.uploads) == sorted(f"{a.id}.png" for a in ctx.articles)  # обложки — по разу
    assert "telegra.ph/file/" in [p for m, p in fake.calls if m == "createPage"][0]["content"]

    fake.calls.clear()
    assert await tg.sync(ctx.articles) == urls  # ничего не поменялось — ничего не отправляем
    assert fake.calls == []

    changed = [ctx.articles[0].model_copy(update={"title": "Новое название"})] + ctx.articles[1:]
    again = await Telegraph(tmp_path / "telegraph.json", "Курс", call=fake, upload=fake.upload).sync(changed)
    assert len(fake.uploads) == len(ctx.articles)  # обложки не перезагружались
    assert [m for m, _ in fake.calls] == [f"editPage/{urls[changed[0].id].rsplit('/', 1)[1]}"]
    assert again == urls  # ссылка та же


async def test_sync_failure_keeps_bot_reading(tmp_path, ctx):
    fake = FakeTelegraph()
    first = ctx.articles[0]
    fake.fail.add(f"{first.emoji} {first.title}")
    urls = await Telegraph(tmp_path / "telegraph.json", "Курс", call=fake, upload=fake.upload).sync(ctx.articles)
    assert first.id not in urls and len(urls) == len(ctx.articles) - 1


async def test_cover_upload_refused_once_then_skipped(tmp_path, ctx):
    fake = FakeTelegraph()
    tries = []

    async def broken(data, filename):
        tries.append(filename)
        raise TelegraphError("Unknown error")

    urls = await Telegraph(tmp_path / "telegraph.json", "Курс", call=fake, upload=broken).sync(ctx.articles)
    assert len(urls) == len(ctx.articles) and len(tries) == 1  # статьи вышли, загрузку пробовали один раз
