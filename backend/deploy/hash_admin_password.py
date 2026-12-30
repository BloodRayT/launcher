# -*- coding: utf-8 -*-
"""Миграция главного пароля админ-панели в PBKDF2-хэш.

Бэкенд (admin_panel._master_matches) понимает оба формата файла ADMIN_PASSWORD_FILE:
открытый текст (старый) и `pbkdf2$соль$хэш` (новый). Этот скрипт один раз переводит
файл на хэш, не трогая сам пароль.

Запуск на сервере:
    cd /opt/fenixcraft/backend
    python3 deploy/hash_admin_password.py            # plaintext -> хэш (бэкап в .bak)
    python3 deploy/hash_admin_password.py --set      # новый пароль из переменной ADMIN_NEW_PASSWORD

Переменные окружения: ADMIN_PASSWORD_FILE (путь к файлу пароля).
"""
import hashlib
import os
import secrets
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PASSWORD_FILE = os.getenv("ADMIN_PASSWORD_FILE", os.path.join(BASE_DIR, "admin_password.txt"))
PBKDF2_ROUNDS = 120_000


def _hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), PBKDF2_ROUNDS)
    return f"pbkdf2${salt}${digest.hex()}"


def _read_plain() -> str:
    with open(PASSWORD_FILE, "r", encoding="utf-8") as handle:
        for line in handle:
            value = line.strip()
            if value and not value.startswith("#"):
                return value
    return ""


def main() -> int:
    if not os.path.isfile(PASSWORD_FILE):
        print(f"Файл не найден: {PASSWORD_FILE}", file=sys.stderr)
        return 1
    current = _read_plain()
    if not current:
        print("Файл пуст — вход и так запрещён, нечего хэшировать.", file=sys.stderr)
        return 1
    if current.startswith("pbkdf2$"):
        print("Файл уже в формате хэша — ничего не делаю.")
        return 0

    if "--set" in sys.argv:
        new_password = os.getenv("ADMIN_NEW_PASSWORD", "")
        if not new_password:
            print("Для --set задайте переменную ADMIN_NEW_PASSWORD.", file=sys.stderr)
            return 1
        value = _hash_password(new_password)
    else:
        value = _hash_password(current)

    backup = PASSWORD_FILE + ".bak"
    if not os.path.exists(backup):
        os.replace(PASSWORD_FILE, backup)
        print(f"Бэкап открытого пароля: {backup} (удалите его после проверки)")
    else:
        # Бэкап уже есть — не перезаписываем, оригинал просто заменяем.
        os.replace(PASSWORD_FILE, PASSWORD_FILE + ".old")
    with open(PASSWORD_FILE, "w", encoding="utf-8") as handle:
        handle.write("# Главный пароль админ-панели (PBKDF2-хэш; формат pbkdf2$соль$хэш).\n")
        handle.write(value + "\n")
    os.chmod(PASSWORD_FILE, 0o600)
    print(f"Готово: {PASSWORD_FILE} теперь хранит хэш.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())