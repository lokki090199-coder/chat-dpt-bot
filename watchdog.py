"""Сторож бота CHAT DPT: запускает bot.py и перезапускает его при падении."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent
LOG = BASE / "watchdog.log"


def log(message: str) -> None:
    try:
        with LOG.open("a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")
    except OSError:
        pass


def main() -> None:
    python_exe = Path(sys.executable).with_name("python.exe")
    if not python_exe.exists():
        python_exe = Path(sys.executable)
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    log("watchdog started")
    while True:
        try:
            with (BASE / "bot.out.log").open("ab") as out, (BASE / "bot.err.log").open("ab") as err:
                proc = subprocess.Popen(
                    [str(python_exe), str(BASE / "bot.py")],
                    cwd=str(BASE),
                    stdout=out,
                    stderr=err,
                    creationflags=creationflags,
                )
                log(f"bot started pid={proc.pid}")
                code = proc.wait()
                log(f"bot exited code={code}")
        except Exception as exc:  # noqa: BLE001
            log(f"watchdog error: {exc!r}")
        time.sleep(5)


if __name__ == "__main__":
    main()
