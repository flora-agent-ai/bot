"""Перенос учеников между базами (например, с компьютера на сервер).

    python -m app.transfer export        # data/luaokurs.db → data/import.txt (одна строка)

Строку из data/import.txt вставить в переменную IMPORT_DATA на сервере: при запуске бот загрузит её,
только если его база ещё пустая (повторный запуск ничего не затрёт). После переезда переменную можно удалить.
В строке — ученики, прогресс, собранные игры, доступы и ключ telegra.ph: не публикуйте её.
Банк вопросов квиза не переносится — он заново соберётся из уроков.
"""

import base64
import gzip
import json
import logging
import sys
from pathlib import Path

from .config import Settings
from .db import DB

log = logging.getLogger(__name__)

TABLES = ("users", "progress", "user_vars", "project_parts", "access", "kv")


def export_data(db: DB, telegraph_file: Path | None = None) -> str:
    data = {t: [dict(r) for r in db.conn.execute(f"SELECT * FROM {t}")] for t in TABLES}
    for u in data["users"]:
        u["quiz_qid"] = None  # номера вопросов в новой базе будут другими
    if telegraph_file and telegraph_file.exists() and not any(r["key"] == "telegraph" for r in data["kv"]):
        data["kv"].append({"key": "telegraph", "value": telegraph_file.read_text(encoding="utf-8")})
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
    return base64.b64encode(gzip.compress(raw, 9)).decode()


def import_data(db: DB, blob: str) -> dict[str, int] | None:
    """Загружает перенос в пустую базу; None — база уже не пустая, ничего не делали."""
    if not db.is_empty():
        return None
    data = json.loads(gzip.decompress(base64.b64decode(blob.strip())))
    counts = {}
    for table in TABLES:
        rows = data.get(table, [])
        for row in rows:
            cols = list(row)
            db.conn.execute(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))}) "
                            "ON CONFLICT DO NOTHING", tuple(row.values()))
        counts[table] = len(rows)
    db.conn.commit()
    return counts


def main() -> None:
    if sys.argv[1:2] != ["export"]:
        print(__doc__)
        return
    settings = Settings()
    db = DB(settings.data_dir / "luaokurs.db")
    blob = export_data(db, settings.data_dir / "telegraph.json")
    out = settings.data_dir / "import.txt"
    out.write_text(blob, encoding="utf-8")
    users = db.conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    print(f"Учеников: {users}. Строка для IMPORT_DATA ({len(blob)} символов) — в файле {out}")


if __name__ == "__main__":
    main()
