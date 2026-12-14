"""База: ученики, прогресс по курсам, викторины, банк вопросов квиза, игры учеников, доступ.

Две базы на выбор: SQLite-файл (компьютер, тесты) или PostgreSQL (сервер: DATABASE_URL).
Запросы крошечные, поэтому обычное синхронное подключение без пула и потоков.
SQL пишется так, чтобы работал в обеих: ON CONFLICT вместо INSERT OR …, RETURNING вместо lastrowid.
"""

import hashlib
import json
import logging
import sqlite3
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY,   -- Telegram user id
    name          TEXT NOT NULL DEFAULT '',
    username      TEXT NOT NULL DEFAULT '',     -- @username в Telegram, без @
    track         TEXT NOT NULL DEFAULT 'obby',  -- курс, который ученик проходит сейчас
    xp            INTEGER NOT NULL DEFAULT 0,
    streak        INTEGER NOT NULL DEFAULT 0,   -- серия дней подряд
    last_active   TEXT,
    remind_hour   INTEGER NOT NULL,
    reminded_on   TEXT,
    blocked       INTEGER NOT NULL DEFAULT 0,   -- ученик заблокировал бота
    quiz_qid      INTEGER,                      -- вопрос квиза, на который ждём ответ
    quiz_combo    INTEGER NOT NULL DEFAULT 0,
    quiz_best     INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS progress (        -- прогресс ученика в каждом курсе
    user_id     INTEGER NOT NULL,
    track       TEXT NOT NULL,
    day_done    INTEGER NOT NULL DEFAULT 0,  -- последний пройденный день
    day_done_on TEXT,                        -- когда его прошёл (YYYY-MM-DD)
    cur_day     INTEGER,                     -- урок, который идёт сейчас
    cur_step    INTEGER NOT NULL DEFAULT 0,  -- шаг, на котором ученик сейчас
    scratch     TEXT NOT NULL DEFAULT '{}',  -- состояние текущего шага: попытки, решён ли, кусочки
    PRIMARY KEY (user_id, track)
);
CREATE TABLE IF NOT EXISTS polls (
    poll_id  TEXT PRIMARY KEY,
    user_id  INTEGER NOT NULL,
    day      INTEGER NOT NULL,
    step     INTEGER NOT NULL,
    answer   INTEGER NOT NULL,
    track    TEXT NOT NULL DEFAULT 'obby'
);
CREATE TABLE IF NOT EXISTS quiz_pool (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    max_day   INTEGER NOT NULL,     -- вопрос только по темам дней 1..max_day
    source    TEXT NOT NULL,        -- 'course' (из уроков) или 'ai' (нейросеть)
    checked   INTEGER NOT NULL DEFAULT 0,  -- ответ сверен с настоящим luau
    hash      TEXT NOT NULL UNIQUE,
    data      TEXT NOT NULL,        -- {"question", "code", "options", "answer", "explain"}
    track     TEXT NOT NULL DEFAULT 'obby'
);
CREATE TABLE IF NOT EXISTS user_vars (       -- ответы ученика: название игры и т.п.
    user_id  INTEGER NOT NULL,
    key      TEXT NOT NULL,
    value    TEXT NOT NULL,
    PRIMARY KEY (user_id, key)
);
CREATE TABLE IF NOT EXISTS project_parts (   -- кусочки игры, которые ученик собрал сам
    user_id  INTEGER NOT NULL,
    track    TEXT NOT NULL,
    file     TEXT NOT NULL,
    day      INTEGER NOT NULL,
    step     INTEGER NOT NULL,
    code     TEXT NOT NULL,
    PRIMARY KEY (user_id, track, day, step)
);
CREATE TABLE IF NOT EXISTS access (          -- кого пустил или закрыл администратор из бота
    key      TEXT PRIMARY KEY,                 -- Telegram id цифрами или username без @ в нижнем регистре
    allowed  INTEGER NOT NULL DEFAULT 1,       -- 0 — доступ закрыт (сильнее, чем ALLOWED_USERS в .env)
    name     TEXT NOT NULL DEFAULT '',
    added_on TEXT
);
CREATE TABLE IF NOT EXISTS kv (              -- служебные настройки: ключ telegra.ph и т.п.
    key    TEXT PRIMARY KEY,
    value  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS quiz_seen (
    user_id  INTEGER NOT NULL,
    qid      INTEGER NOT NULL,
    PRIMARY KEY (user_id, qid)
);
"""

USER_COLS = ("id", "name", "username", "track", "xp", "streak", "last_active", "remind_hour", "reminded_on",
             "blocked", "quiz_qid", "quiz_combo", "quiz_best")


@dataclass
class User:
    id: int
    name: str
    username: str
    track: str
    xp: int
    streak: int
    last_active: str | None
    remind_hour: int
    reminded_on: str | None
    blocked: bool
    quiz_qid: int | None
    quiz_combo: int
    quiz_best: int


@dataclass
class Progress:
    user_id: int
    track: str
    day_done: int = 0
    day_done_on: str | None = None
    cur_day: int | None = None
    cur_step: int = 0
    scratch: dict = None

    def __post_init__(self):
        if self.scratch is None:
            self.scratch = {}


@dataclass
class Question:
    id: int
    track: str
    max_day: int
    source: str
    checked: bool
    question: str
    options: list[str]
    answer: int
    code: str = ""
    numbered: bool = False
    explain: str = ""


def question_hash(q: dict) -> str:
    key = (q["question"].strip().lower() + "\n" + q.get("code", "").strip()).encode()
    return hashlib.sha1(key).hexdigest()


class Row(tuple):
    """Строка результата для PostgreSQL: как sqlite3.Row — row[0], row["name"], dict(row)."""

    def __new__(cls, names, values):
        row = super().__new__(cls, values)
        row._names = names
        return row

    def __getitem__(self, key):
        if isinstance(key, str):
            return tuple.__getitem__(self, self._names.index(key))
        return tuple.__getitem__(self, key)

    def keys(self):
        return list(self._names)


def _pg_rows(cursor):
    names = [c.name for c in cursor.description or []]
    return lambda values: Row(names, values)


def to_postgres(sql: str) -> str:
    """Схема и запросы SQLite → PostgreSQL: id Telegram не влезают в 32 бита, плейсхолдеры %s."""
    sql = sql.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY")
    sql = sql.replace("INTEGER", "BIGINT")
    return sql.replace("?", "%s")


class Conn:
    """Одно подключение к SQLite или PostgreSQL с одинаковым интерфейсом: execute → курсор со строками Row."""

    def __init__(self, target: Path | str):
        self.url = str(target)
        self.postgres = self.url.startswith(("postgres://", "postgresql://"))
        self._connect()

    def _connect(self) -> None:
        if self.postgres:
            import psycopg  # нужен только на сервере
            self.raw = psycopg.connect(self.url, autocommit=True, row_factory=_pg_rows)
        else:
            path = Path(self.url)
            path.parent.mkdir(parents=True, exist_ok=True)
            self.raw = sqlite3.connect(path)
            self.raw.row_factory = sqlite3.Row

    def execute(self, sql: str, params=()):
        if not self.postgres:
            return self.raw.execute(sql, params)
        import psycopg
        try:
            return self.raw.execute(to_postgres(sql), params)
        except psycopg.OperationalError:  # сервер базы перезапускали — подключаемся заново и повторяем
            log.warning("PostgreSQL: подключение потеряно, переподключаюсь")
            self._connect()
            return self.raw.execute(to_postgres(sql), params)

    def script(self, sql: str) -> None:
        if not self.postgres:
            self.raw.executescript(sql)
            return
        for statement in sql.split(";"):
            if statement.strip():
                self.execute(statement)

    def commit(self) -> None:
        if not self.postgres:  # PostgreSQL работает в autocommit
            self.raw.commit()


def _columns(conn, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def migrate(conn) -> None:
    """Базы первой версии (один курс): переносим прогресс в курс obby и добавляем колонки track."""
    users = _columns(conn, "users")
    if users and "track" not in users:
        conn.execute("ALTER TABLE users ADD COLUMN track TEXT NOT NULL DEFAULT 'obby'")
    if users and "username" not in users:
        conn.execute("ALTER TABLE users ADD COLUMN username TEXT NOT NULL DEFAULT ''")
    if "day_done" in users:  # старый прогресс жил прямо в users
        conn.execute("CREATE TABLE IF NOT EXISTS progress (user_id INTEGER NOT NULL, track TEXT NOT NULL, "
                     "day_done INTEGER NOT NULL DEFAULT 0, day_done_on TEXT, cur_day INTEGER, "
                     "cur_step INTEGER NOT NULL DEFAULT 0, scratch TEXT NOT NULL DEFAULT '{}', "
                     "PRIMARY KEY (user_id, track))")
        conn.execute("INSERT INTO progress SELECT id, 'obby', day_done, day_done_on, cur_day, "
                     "cur_step, scratch FROM users WHERE day_done > 0 OR cur_day IS NOT NULL ON CONFLICT DO NOTHING")
        for col in ("day_done", "day_done_on", "cur_day", "cur_step", "scratch"):
            conn.execute(f"ALTER TABLE users DROP COLUMN {col}")
    for table in ("polls", "quiz_pool"):
        cols = _columns(conn, table)
        if cols and "track" not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN track TEXT NOT NULL DEFAULT 'obby'")
    parts = _columns(conn, "project_parts")
    if parts and "track" not in parts:  # ключ таблицы меняется — пересоздаём
        conn.execute("ALTER TABLE project_parts RENAME TO project_parts_v1")
        conn.execute("CREATE TABLE project_parts (user_id INTEGER NOT NULL, track TEXT NOT NULL, "
                     "file TEXT NOT NULL, day INTEGER NOT NULL, step INTEGER NOT NULL, code TEXT NOT NULL, "
                     "PRIMARY KEY (user_id, track, day, step))")
        conn.execute("INSERT INTO project_parts SELECT user_id, 'obby', file, day, step, code FROM project_parts_v1")
        conn.execute("DROP TABLE project_parts_v1")
    conn.commit()


class DB:
    def __init__(self, target: Path | str):
        """target — путь к файлу SQLite или адрес PostgreSQL (postgresql://…)."""
        self.conn = Conn(target)
        if not self.conn.postgres:  # базы первых версий бывают только в SQLite
            migrate(self.conn)
        self.conn.script(SCHEMA)

    @property
    def postgres(self) -> bool:
        return self.conn.postgres

    def is_empty(self) -> bool:
        return self.conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0

    # --- служебные значения ---

    def get_kv(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def set_kv(self, key: str, value: str) -> None:
        self.conn.execute("INSERT INTO kv (key, value) VALUES (?, ?) "
                          "ON CONFLICT (key) DO UPDATE SET value = excluded.value", (key, value))
        self.conn.commit()

    # --- ученики ---

    def get_user(self, user_id: int) -> User | None:
        row = self.conn.execute(f"SELECT {', '.join(USER_COLS)} FROM users WHERE id = ?", (user_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["blocked"] = bool(d["blocked"])
        return User(**d)

    def ensure_user(self, user_id: int, name: str, remind_hour: int, username: str = "") -> User:
        self.conn.execute(
            "INSERT INTO users (id, name, username, remind_hour) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET name = excluded.name, username = excluded.username, blocked = 0",
            (user_id, name, username, remind_hour),
        )
        self.conn.commit()
        return self.get_user(user_id)

    def update_user(self, user_id: int, **fields) -> None:
        cols = ", ".join(f"{k} = ?" for k in fields)
        self.conn.execute(f"UPDATE users SET {cols} WHERE id = ?", (*fields.values(), user_id))
        self.conn.commit()

    def all_users(self, with_blocked: bool = False) -> list[User]:
        where = "" if with_blocked else " WHERE blocked = 0"
        ids = [r[0] for r in self.conn.execute(f"SELECT id FROM users{where} ORDER BY last_active DESC NULLS LAST, id")]
        return [self.get_user(i) for i in ids]

    # --- доступ ---

    def set_access(self, key: str, allowed: bool, name: str = "", today: str | None = None) -> None:
        self.conn.execute(
            "INSERT INTO access (key, allowed, name, added_on) VALUES (?, ?, ?, ?) ON CONFLICT(key) DO UPDATE "
            "SET allowed = excluded.allowed, "
            "name = CASE WHEN excluded.name != '' THEN excluded.name ELSE access.name END",
            (key.lower(), int(allowed), name, today),
        )
        self.conn.commit()

    def remove_access(self, key: str) -> bool:
        cur = self.conn.execute("DELETE FROM access WHERE key = ?", (key.lower(),))
        self.conn.commit()
        return cur.rowcount > 0

    def access_rows(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute("SELECT * FROM access ORDER BY added_on, key")]

    def access_state(self, user_id: int, username: str | None) -> bool | None:
        """False — закрыт из бота, True — открыт из бота, None — бот про него ничего не решал."""
        keys = [str(user_id)] + ([username.lower()] if username else [])
        rows = [r[0] for r in self.conn.execute(
            f"SELECT allowed FROM access WHERE key IN ({', '.join('?' * len(keys))})", keys)]
        if not rows:
            return None
        return all(rows)

    # --- прогресс по курсам ---

    def get_progress(self, user_id: int, track: str) -> Progress:
        row = self.conn.execute("SELECT * FROM progress WHERE user_id = ? AND track = ?",
                                (user_id, track)).fetchone()
        if not row:
            return Progress(user_id, track)
        d = dict(row)
        d["scratch"] = json.loads(d["scratch"])
        return Progress(**d)

    def update_progress(self, user_id: int, track: str, **fields) -> None:
        if "scratch" in fields:
            fields["scratch"] = json.dumps(fields["scratch"], ensure_ascii=False)
        self.conn.execute("INSERT INTO progress (user_id, track) VALUES (?, ?) ON CONFLICT DO NOTHING",
                          (user_id, track))
        cols = ", ".join(f"{k} = ?" for k in fields)
        self.conn.execute(f"UPDATE progress SET {cols} WHERE user_id = ? AND track = ?",
                          (*fields.values(), user_id, track))
        self.conn.commit()

    # --- игра ученика ---

    def set_var(self, user_id: int, key: str, value: str) -> None:
        self.conn.execute("INSERT INTO user_vars (user_id, key, value) VALUES (?, ?, ?) "
                          "ON CONFLICT (user_id, key) DO UPDATE SET value = excluded.value", (user_id, key, value))
        self.conn.commit()

    def get_vars(self, user_id: int) -> dict[str, str]:
        rows = self.conn.execute("SELECT key, value FROM user_vars WHERE user_id = ?", (user_id,))
        return {k: v for k, v in rows}

    def save_part(self, user_id: int, track: str, file: str, day: int, step: int, code: str) -> None:
        self.conn.execute("INSERT INTO project_parts (user_id, track, file, day, step, code) VALUES (?, ?, ?, ?, ?, ?) "
                          "ON CONFLICT (user_id, track, day, step) DO UPDATE SET file = excluded.file, code = excluded.code",
                          (user_id, track, file, day, step, code))
        self.conn.commit()

    def get_parts(self, user_id: int, track: str) -> dict[tuple[int, int], tuple[str, str]]:
        """{(день, шаг): (файл, код)}"""
        rows = self.conn.execute("SELECT day, step, file, code FROM project_parts WHERE user_id = ? AND track = ?",
                                 (user_id, track))
        return {(d, st): (f, c) for d, st, f, c in rows}

    # --- встроенные викторины Telegram ---

    def save_poll(self, poll_id: str, user_id: int, track: str, day: int, step: int, answer: int) -> None:
        self.conn.execute("INSERT INTO polls (poll_id, user_id, day, step, answer, track) VALUES (?, ?, ?, ?, ?, ?) "
                          "ON CONFLICT (poll_id) DO UPDATE SET user_id = excluded.user_id, day = excluded.day, "
                          "step = excluded.step, answer = excluded.answer, track = excluded.track",
                          (poll_id, user_id, day, step, answer, track))
        self.conn.commit()

    def get_poll(self, poll_id: str):
        return self.conn.execute("SELECT * FROM polls WHERE poll_id = ?", (poll_id,)).fetchone()

    # --- банк вопросов квиза ---

    def add_question(self, q: dict, track: str, max_day: int, source: str, checked: bool) -> int | None:
        """Добавляет вопрос; повтор (тот же текст и код) молча пропускается. Возвращает id или None."""
        data = {k: q[k] for k in ("question", "code", "numbered", "options", "answer", "explain") if k in q}
        row = self.conn.execute(
            "INSERT INTO quiz_pool (max_day, source, checked, hash, data, track) VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (hash) DO NOTHING RETURNING id",
            (max_day, source, int(checked), question_hash(q), json.dumps(data, ensure_ascii=False), track),
        ).fetchone()
        self.conn.commit()
        return row[0] if row else None

    def get_question(self, qid: int) -> Question | None:
        row = self.conn.execute("SELECT * FROM quiz_pool WHERE id = ?", (qid,)).fetchone()
        return self._question(row) if row else None

    _UNSEEN = ("FROM quiz_pool WHERE track = ? AND max_day <= ? "
               "AND id NOT IN (SELECT qid FROM quiz_seen WHERE user_id = ?)")

    def next_question(self, user_id: int, track: str, max_day: int) -> Question | None:
        """Случайный ещё не виденный вопрос курса; сначала — по темам самого свежего дня."""
        row = self.conn.execute(f"SELECT * {self._UNSEEN} ORDER BY max_day = ? DESC, RANDOM() LIMIT 1",
                                (track, max_day, user_id, max_day)).fetchone()
        return self._question(row) if row else None

    def unseen_count(self, user_id: int, track: str, max_day: int) -> int:
        return self.conn.execute(f"SELECT COUNT(*) {self._UNSEEN}", (track, max_day, user_id)).fetchone()[0]

    def recent_questions(self, track: str, max_day: int, limit: int = 40) -> list[str]:
        rows = self.conn.execute("SELECT data FROM quiz_pool WHERE track = ? AND max_day = ? "
                                 "ORDER BY id DESC LIMIT ?", (track, max_day, limit))
        return [json.loads(r[0])["question"] for r in rows]

    def mark_seen(self, user_id: int, qid: int) -> None:
        self.conn.execute("INSERT INTO quiz_seen (user_id, qid) VALUES (?, ?) ON CONFLICT DO NOTHING", (user_id, qid))
        self.conn.commit()

    def reset_seen(self, user_id: int, track: str) -> None:
        self.conn.execute("DELETE FROM quiz_seen WHERE user_id = ? AND qid IN "
                          "(SELECT id FROM quiz_pool WHERE track = ?)", (user_id, track))
        self.conn.commit()

    @staticmethod
    def _question(row) -> Question:
        data = json.loads(row["data"])
        return Question(id=row["id"], track=row["track"], max_day=row["max_day"], source=row["source"],
                        checked=bool(row["checked"]), question=data["question"],
                        options=data["options"], answer=data["answer"],
                        code=data.get("code", ""), numbered=data.get("numbered", False),
                        explain=data.get("explain", ""))
