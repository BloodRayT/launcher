"""Двухфакторная аутентификация (TOTP, RFC 6238) для админ-панели FenixCraft.

Своя реализация без внешних зависимостей: HMAC-SHA1, 6 цифр, шаг 30 секунд —
этот же стандарт используют Google Authenticator, Authy, FreeOTP и Яндекс.Ключ.
Секрет хранится в файле (base32); файл существует — 2FA включена.
"""
import base64
import hashlib
import hmac
import os
import secrets
import struct
import time
import urllib.parse

# Base32 (RFC 4648) без padding — так секреты показываются в приложениях.
_B32_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
STEP_SECONDS = 30
DIGITS = 6
# Окно проверки: принимаем код и из предыдущего, и из следующего шага (±30 c).
WINDOW_STEPS = 1


def generate_secret() -> str:
    """Новый случайный секрет: 20 байт в base32 (160 бит, как у RFC 4226)."""
    raw = secrets.token_bytes(20)
    return _b32_encode(raw)


def _b32_encode(raw: bytes) -> str:
    bits = "".join(f"{byte:08b}" for byte in raw)
    # Base32 набирается по 5 бит; хвост дополняем нулями.
    bits += "0" * ((5 - len(bits) % 5) % 5)
    out = "".join(_B32_ALPHABET[int(bits[i:i + 5], 2)] for i in range(0, len(bits), 5))
    return out


def _b32_decode(secret: str) -> bytes:
    clean = "".join(ch for ch in secret.upper().replace(" ", "") if ch in _B32_ALPHABET)
    if len(clean) < 8:
        raise ValueError("Слишком короткий секрет 2FA.")
    bits = "".join(f"{_B32_ALPHABET.index(ch):05b}" for ch in clean)
    return bytes(int(bits[i:i + 8], 2) for i in range(0, len(bits) // 8 * 8, 8))


def code_at(secret: str, counter: int) -> str:
    """Код TOTP для произвольного счётчика времени (для тестов)."""
    digest = hmac.new(_b32_decode(secret), struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    binary = ((digest[offset] & 0x7F) << 24) | (digest[offset + 1] << 16) \
        | (digest[offset + 2] << 8) | digest[offset + 3]
    return str(binary % 10 ** DIGITS).zfill(DIGITS)


def current_code(secret: str, ts: float | None = None) -> str:
    """Текущий код для секретa (ts — для тестов)."""
    return code_at(secret, int((ts if ts is not None else time.time()) // STEP_SECONDS))


def verify(secret: str, code: str, ts: float | None = None, window: int = WINDOW_STEPS) -> bool:
    """Проверить шестизначный код с допуском ±window шагов (часовые пояса)."""
    code = (code or "").strip().replace(" ", "")
    if not code.isdigit() or len(code) != DIGITS:
        return False
    now = int((ts if ts is not None else time.time()) // STEP_SECONDS)
    for step in range(-window, window + 1):
        if hmac.compare_digest(code_at(secret, now + step), code):
            return True
    return False


def otpauth_url(secret: str, account: str = "admin", issuer: str = "FenixCraft") -> str:
    """Ссылка otpauth:// для ручного ввода или QR-кода в приложении-аутентификаторе."""
    label = urllib.parse.quote(f"{issuer}:{account}")
    params = urllib.parse.urlencode({"secret": secret, "issuer": issuer, "algorithm": "SHA1",
                                     "digits": DIGITS, "period": STEP_SECONDS})
    return f"otpauth://totp/{label}?{params}"


def read_secret(path: str) -> str:
    """Секрет из файла; пустая строка — 2FA не настроена."""
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return handle.read().strip()
    except OSError:
        return ""


def write_secret(path: str, secret: str) -> None:
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write(secret + "\n")
    os.replace(tmp, path)


def remove_secret(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass
