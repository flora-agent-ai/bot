"""Статьи на telegra.ph: в Telegram такие ссылки открываются «мгновенным просмотром», как посты в каналах.

Включается в .env: TELEGRAPH=true. Страницы на telegra.ph публичные и не удаляются — их можно только
переписать. Адреса страниц и ключ аккаунта хранятся в базе (ключ kv «telegraph»), изменённые статьи
переписываются при следующем запуске бота.
"""

import hashlib
import json
import logging
import re
import ssl
from collections.abc import Awaitable, Callable
from pathlib import Path

import aiohttp
import certifi

from .content import Article

log = logging.getLogger(__name__)

API = "https://api.telegra.ph"
INLINE = re.compile(r"`([^`]+)`|\*\*(.+?)\*\*")

Call = Callable[[str, dict], Awaitable[dict]]


class TelegraphError(Exception):
    pass


def inline(text: str) -> list:
    """Мини-разметка статей (`код`, **жирный**) → узлы Telegraph."""
    out, pos = [], 0
    for m in INLINE.finditer(text):
        if m.start() > pos:
            out.append(text[pos:m.start()])
        if m[1] is not None:
            out.append({"tag": "code", "children": [m[1]]})
        else:
            out.append({"tag": "b", "children": inline(m[2])})
        pos = m.end()
    if pos < len(text):
        out.append(text[pos:])
    return out


def block_nodes(block: str) -> list:
    """Абзац: строки «• …» подряд — список, остальные строки — абзац с переносами."""
    nodes, para, items = [], [], []

    def flush():
        if para:
            children = []
            for i, line in enumerate(para):
                if i:
                    children.append({"tag": "br"})
                children += inline(line)
            nodes.append({"tag": "p", "children": children})
            para.clear()
        if items:
            nodes.append({"tag": "ul", "children": [{"tag": "li", "children": inline(t)} for t in items]})
            items.clear()

    for line in block.split("\n"):
        line = line.strip()
        if line.startswith("•"):
            if para:
                flush()
            items.append(line.lstrip("• ").strip())
        elif line:
            if items:
                flush()
            para.append(line)
    flush()
    return nodes


def article_nodes(article: Article, bot_url: str = "", cover_url: str = "") -> list:
    nodes = [{"tag": "figure", "children": [{"tag": "img", "attrs": {"src": cover_url}}]}] if cover_url else []
    for page in article.pages:
        for block in page.text.strip().split("\n\n"):
            nodes += block_nodes(block)
        if page.code:
            nodes.append({"tag": "pre", "children": [page.code.rstrip("\n")]})
    if bot_url:
        nodes += [{"tag": "hr"}, {"tag": "p", "children": [
            "Учись делать игры для Roblox по шагам: ",
            {"tag": "a", "attrs": {"href": bot_url}, "children": ["вернуться в бота 🎮"]},
        ]}]
    return nodes


def _session() -> aiohttp.ClientSession:
    # Сертификаты из certifi, как у aiogram: в Python с python.org свои корневые сертификаты не настроены
    connector = aiohttp.TCPConnector(ssl=ssl.create_default_context(cafile=certifi.where()))
    return aiohttp.ClientSession(connector=connector, timeout=aiohttp.ClientTimeout(total=60))


async def http_upload(data: bytes, filename: str) -> str:
    """Загружает картинку на telegra.ph и возвращает её адрес."""
    form = aiohttp.FormData()
    form.add_field("file", data, filename=filename, content_type="image/png")
    async with _session() as session:
        async with session.post("https://telegra.ph/upload", data=form) as resp:
            result = await resp.json(content_type=None)
    if not isinstance(result, list) or not result or "src" not in result[0]:
        raise TelegraphError(f"upload: {result}")
    src = result[0]["src"]
    return src if src.startswith("http") else "https://telegra.ph" + src


async def http_call(method: str, params: dict) -> dict:
    async with _session() as session:
        async with session.post(f"{API}/{method}", data=params) as resp:
            data = await resp.json(content_type=None)
    if not data.get("ok"):
        raise TelegraphError(data.get("error", "unknown error"))
    return data["result"]


class FileState:
    """Состояние в JSON-файле (тесты и старые установки)."""

    def __init__(self, path: Path):
        self.path = path

    def load(self) -> dict | None:
        return json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else None

    def save(self, state: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")


class DBState:
    """Состояние в базе бота — переживает пересборку сервера."""

    def __init__(self, db, key: str = "telegraph"):
        self.db, self.key = db, key

    def load(self) -> dict | None:
        raw = self.db.get_kv(self.key)
        return json.loads(raw) if raw else None

    def save(self, state: dict) -> None:
        self.db.set_kv(self.key, json.dumps(state, ensure_ascii=False))


class Telegraph:
    def __init__(self, state: Path | FileState | DBState, author: str, call: Call = http_call, upload=http_upload):
        self.state = FileState(state) if isinstance(state, Path) else state
        self.author = author
        self.call = call
        self.upload = upload
        self.upload_broken = False  # telegra.ph отказал в загрузке — больше не пробуем до перезапуска

    def _load(self) -> dict:
        return self.state.load() or {"token": "", "pages": {}, "covers": {}}

    def _save(self, state: dict) -> None:
        self.state.save(state)

    async def sync(self, articles: list[Article], bot_url: str = "") -> dict[str, str]:
        """Публикует новые статьи и переписывает изменённые. Возвращает {id статьи: ссылка}."""
        state = self._load()
        if not state["token"]:
            account = await self.call("createAccount", {"short_name": "luaokurs", "author_name": self.author})
            state["token"] = account["access_token"]
            self._save(state)
        urls = {}
        for a in articles:
            cover_url = await self._cover(state, a)
            content = json.dumps(article_nodes(a, bot_url, cover_url), ensure_ascii=False)
            title = f"{a.emoji} {a.title}"
            digest = hashlib.sha256(f"{title}\n{self.author}\n{content}".encode()).hexdigest()[:16]
            known = state["pages"].get(a.id)
            if known and known["hash"] == digest:
                urls[a.id] = known["url"]
                continue
            params = {"access_token": state["token"], "title": title, "author_name": self.author,
                      "content": content}
            try:
                if known:
                    page = await self.call(f"editPage/{known['path']}", params)
                else:
                    page = await self.call("createPage", params)
            except Exception as e:  # статья откроется в боте, попробуем при следующем запуске
                log.warning("Telegraph: статья %s не опубликована: %s", a.id, e)
                if known:
                    urls[a.id] = known["url"]
                continue
            state["pages"][a.id] = {"path": page["path"], "url": page["url"], "hash": digest}
            self._save(state)
            urls[a.id] = page["url"]
        return urls

    async def _cover(self, state: dict, a: Article) -> str:
        """Адрес обложки на telegra.ph; картинка загружается заново, только если файл поменялся."""
        if not a.cover:
            return ""
        data = Path(a.cover).read_bytes()
        digest = hashlib.sha256(data).hexdigest()[:16]
        covers = state.setdefault("covers", {})
        known = covers.get(a.id)
        if known and known["hash"] == digest:
            return known["src"]
        if self.upload_broken:
            return known["src"] if known else ""
        try:
            src = await self.upload(data, f"{a.id}.png")
        except Exception as e:  # без обложки статья всё равно опубликуется
            log.warning("Telegraph: обложки не загружаются (%s) — статьи выйдут без картинок", e)
            self.upload_broken = True
            return known["src"] if known else ""
        covers[a.id] = {"hash": digest, "src": src}
        self._save(state)
        return src
