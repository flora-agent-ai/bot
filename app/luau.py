"""Запуск кода через настоящий интерпретатор Luau.

Используется для кода, который пишем мы или DeepSeek (проверка ответов «что выведет»),
а не для кода учеников. В Luau нет библиотеки io и os.execute, плюс ограничение по времени.
"""

import asyncio
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path


@dataclass
class RunResult:
    ok: bool
    output: str
    error: str = ""


def available(luau_bin: str = "luau") -> bool:
    return shutil.which(luau_bin) is not None


def run(code: str, luau_bin: str = "luau", timeout: float = 3.0) -> RunResult:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "main.luau"
        path.write_text(code, encoding="utf-8")
        try:
            proc = subprocess.run([luau_bin, str(path)], cwd=tmp, capture_output=True,
                                  text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return RunResult(False, "", "timeout")
    if proc.returncode != 0:
        return RunResult(False, proc.stdout.strip(), (proc.stderr or proc.stdout).strip())
    return RunResult(True, proc.stdout.strip())


async def run_async(code: str, luau_bin: str = "luau", timeout: float = 3.0) -> RunResult:
    return await asyncio.to_thread(run, code, luau_bin, timeout)
