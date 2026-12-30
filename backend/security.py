"""Общие средства защиты бекенда FenixCraft.

- Адрес клиента за прокси: `X-Forwarded-For` учитывается только от доверенного прокси.
  Иначе любой мог бы подставить чужой адрес и обойти лимиты запросов.
- Скользящее окно для ограничения частоты публичных запросов.
- Заголовки безопасности поверх всех ответов.
"""
import ipaddress
import os
import threading
import time
from collections import deque
from typing import List

from fastapi import Request
from fastapi.responses import JSONResponse

MAX_ADDRESS_LENGTH = 64

# Публичные JSON-эндпоинты: сколько запросов в минуту с одного адреса.
PUBLIC_RATE_LIMIT = 240
PUBLIC_RATE_WINDOW_SECONDS = 60.0

# Большие файлы и установщик не под счётчиком: их качают по одному, а не флудом.
_RAW_PREFIXES = (
    "/api/launcher/files/",
    "/files/",
    "/api/launcher/updates/",
)

_trusted: List[ipaddress._BaseNetwork] | None = None


def trusted_proxies() -> List[ipaddress._BaseNetwork]:
    """Адреса прокси, которым разрешено дописывать X-Forwarded-For.

    По умолчанию это loopback: бекенд слушает только 127.0.0.1 и за ним стоит nginx.
    Если порт вдруг откроют напрямую, чужой X-Forwarded-For игнорируется.
    """
    global _trusted
    if _trusted is None:
        raw = os.getenv("TRUSTED_PROXIES", "127.0.0.1,::1").strip()
        nets: List[ipaddress._BaseNetwork] = []
        for part in raw.split(","):
            part = part.strip()
            if not part:
                continue
            try:
                nets.append(ipaddress.ip_network(part, strict=False))
            except ValueError:
                continue
        _trusted = nets
    return _trusted


def _is_trusted(address: str) -> bool:
    try:
        addr = ipaddress.ip_address(address)
    except ValueError:
        return False
    return any(addr in net for net in trusted_proxies())


def client_address(request: Request) -> str:
    """Адрес клиента. X-Forwarded-For берём только если прямой сосед — доверенный прокси."""
    peer = request.client.host if request.client else ""
    if peer and _is_trusted(peer):
        forwarded = request.headers.get("x-forwarded-for", "")
        last = forwarded.rsplit(",", 1)[-1].strip()
        if last:
            return last[:MAX_ADDRESS_LENGTH]
    return peer[:MAX_ADDRESS_LENGTH] if peer else "unknown"


class RateLimiter:
    """Скользящее окно: не больше `limit` событий за `window` секунд с одного ключа."""

    def __init__(self, limit: int, window: float, max_keys: int = 65536):
        self.limit = limit
        self.window = window
        self.max_keys = max_keys
        self._hits: dict = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            recent = self._hits.setdefault(key, deque())
            while recent and now - recent[0] > self.window:
                recent.popleft()
            if len(recent) >= self.limit:
                return False
            recent.append(now)
            if len(self._hits) > self.max_keys:
                self._hits.clear()
            return True


_public_limiter = RateLimiter(PUBLIC_RATE_LIMIT, PUBLIC_RATE_WINDOW_SECONDS)


def reset_rate_limit() -> None:
    """Сбрасывает счётчики публичного лимита (используется в тестах)."""
    with _public_limiter._lock:
        _public_limiter._hits.clear()


def _is_limited_path(path: str) -> bool:
    if not path.startswith("/api/launcher/"):
        return False
    if path.startswith(_RAW_PREFIXES):
        return False
    return True


def harden(app) -> None:
    """Подключает заголовки безопасности и ограничение частоты публичных запросов."""

    @app.middleware("http")
    async def _headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        if request.url.path == "/api/launcher/panel/ui":
            # Веб-панель — один доверенный HTML-файл с инлайн-стилями и скриптом.
            # Ей нужен CSP, разрешающий own-origin-запросы и data:-картинки,
            # иначе браузер режет всю разметку панели. Остальным путям — строгий CSP.
            response.headers["Content-Security-Policy"] = (
                "default-src 'none'; "
                "style-src 'unsafe-inline'; "
                "script-src 'unsafe-inline'; "
                "img-src 'self' data:; "
                "font-src 'self'; "
                "connect-src 'self'; "
                "frame-ancestors 'none'"
            )
        else:
            response.headers.setdefault(
                "Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'"
            )
        return response

    @app.middleware("http")
    async def _rate_limit(request: Request, call_next):
        if request.method in ("GET", "HEAD") and _is_limited_path(request.url.path):
            if not _public_limiter.allow(client_address(request)):
                return JSONResponse(
                    {"detail": "Слишком много запросов. Повторите позже."},
                    status_code=429,
                )
        return await call_next(request)
