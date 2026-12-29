"""Шифрование данных бота для GitHub Actions.

Использование:
    python state_crypt.py encrypt <папка_данных> <файл_state.enc>
    python state_crypt.py decrypt <файл_state.enc> <папка_данных>

Пароль берётся из переменной окружения STATE_PASS.
"""

from __future__ import annotations

import base64
import hashlib
import io
import os
import sys
import tarfile
from pathlib import Path

MAGIC = b"CDPT1"
SALT_LEN = 16
ITERATIONS = 200_000


def derive_key(password: str, salt: bytes) -> bytes:
    key = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, ITERATIONS, dklen=32)
    return base64.urlsafe_b64encode(key)


def make_tar(folder: Path) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                tar.add(path, arcname=str(path.relative_to(folder)))
    return buffer.getvalue()


def encrypt_folder(folder: Path, out_file: Path, password: str) -> None:
    from cryptography.fernet import Fernet

    salt = os.urandom(SALT_LEN)
    token = Fernet(derive_key(password, salt)).encrypt(make_tar(folder))
    out_file.write_bytes(MAGIC + salt + token)


def decrypt_file(in_file: Path, folder: Path, password: str) -> None:
    from cryptography.fernet import Fernet, InvalidToken

    raw = in_file.read_bytes()
    if not raw.startswith(MAGIC) or len(raw) < len(MAGIC) + SALT_LEN:
        raise ValueError("Файл состояния повреждён")
    salt = raw[len(MAGIC) : len(MAGIC) + SALT_LEN]
    token = raw[len(MAGIC) + SALT_LEN :]
    try:
        tar_bytes = Fernet(derive_key(password, salt)).decrypt(token)
    except InvalidToken as exc:
        raise ValueError("Неверный пароль STATE_PASS") from exc
    folder.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r") as tar:
        for member in tar.getmembers():
            if not member.isfile():
                continue
            target = (folder / member.name).resolve()
            if folder.resolve() not in target.parents and target != folder.resolve():
                raise ValueError(f"Недопустимый путь в архиве: {member.name}")
        tar.extractall(folder, filter="data")


def main(argv: list[str]) -> int:
    if len(argv) != 4 or argv[1] not in ("encrypt", "decrypt"):
        print(__doc__)
        return 2
    password = os.getenv("STATE_PASS", "")
    if not password:
        print("Не задан STATE_PASS", file=sys.stderr)
        return 2
    action, first, second = argv[1], Path(argv[2]), Path(argv[3])
    try:
        if action == "encrypt":
            encrypt_folder(first, second, password)
            print(f"Зашифровано: {second}")
        else:
            if not first.exists():
                print("Файл состояния не найден — начинаем с пустых данных")
                return 0
            decrypt_file(first, second, password)
            print(f"Расшифровано в {second}")
    except Exception as exc:  # noqa: BLE001
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
