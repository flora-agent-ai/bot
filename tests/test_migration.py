"""База первой версии (один курс, прогресс в users) открывается и переносится в курс obby."""

import sqlite3

from app.db import DB

V1 = """
CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT NOT NULL DEFAULT '', day_done INTEGER NOT NULL DEFAULT 0,
    day_done_on TEXT, cur_day INTEGER, cur_step INTEGER NOT NULL DEFAULT 0, scratch TEXT NOT NULL DEFAULT '{}',
    xp INTEGER NOT NULL DEFAULT 0, streak INTEGER NOT NULL DEFAULT 0, last_active TEXT, remind_hour INTEGER NOT NULL,
    reminded_on TEXT, blocked INTEGER NOT NULL DEFAULT 0, quiz_qid INTEGER, quiz_combo INTEGER NOT NULL DEFAULT 0,
    quiz_best INTEGER NOT NULL DEFAULT 0);
CREATE TABLE polls (poll_id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, day INTEGER NOT NULL,
    step INTEGER NOT NULL, answer INTEGER NOT NULL);
CREATE TABLE quiz_pool (id INTEGER PRIMARY KEY AUTOINCREMENT, max_day INTEGER NOT NULL, source TEXT NOT NULL,
    checked INTEGER NOT NULL DEFAULT 0, hash TEXT NOT NULL UNIQUE, data TEXT NOT NULL);
CREATE TABLE project_parts (user_id INTEGER NOT NULL, file TEXT NOT NULL, day INTEGER NOT NULL,
    step INTEGER NOT NULL, code TEXT NOT NULL, PRIMARY KEY (user_id, day, step));
INSERT INTO users (id, name, day_done, day_done_on, xp, remind_hour) VALUES (1, 'Аня', 3, '2026-12-13', 99, 17);
INSERT INTO users (id, name, cur_day, cur_step, scratch, remind_hour) VALUES (2, 'Боря', 1, 4, '{"attempts": 1}', 18);
INSERT INTO users (id, name, remind_hour) VALUES (3, 'Вика', 17);
INSERT INTO quiz_pool (max_day, source, hash, data) VALUES (1, 'ai', 'h1', '{"question": "q", "options": ["a", "b"], "answer": 0}');
INSERT INTO project_parts VALUES (1, 'Rules', 1, 15, 'Rules.coinValue = 1');
"""


def test_v1_database_is_migrated(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(V1)
    conn.close()

    db = DB(path)
    anya = db.get_user(1)
    assert anya.name == "Аня" and anya.xp == 99 and anya.track == "obby"
    p1 = db.get_progress(1, "obby")
    assert p1.day_done == 3 and p1.day_done_on == "2026-12-13"
    p2 = db.get_progress(2, "obby")
    assert p2.cur_day == 1 and p2.cur_step == 4 and p2.scratch == {"attempts": 1}
    assert db.get_progress(3, "obby").day_done == 0
    assert db.get_parts(1, "obby") == {(1, 15): ("Rules", "Rules.coinValue = 1")}
    assert db.unseen_count(1, "obby", 1) == 1 and db.unseen_count(1, "tycoon", 1) == 0

    DB(path)  # повторное открытие ничего не ломает
    assert db.get_progress(1, "obby").day_done == 3
