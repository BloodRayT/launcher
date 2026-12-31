"""Админ-панель и серверная экономика FenixCraft.

Две половины в одном модуле, потому что они работают с одной базой:

- `/api/launcher/panel/...` — управление для админ-панели (веб-интерфейс
  `admin_ui/` и лаунчер v2): вход по паролю ADMIN_PASSWORD_FILE (главный
  админ) или по логину+паролю доп. учётки; серверная сессия на 12 часов
  (смена пароля, выключение или удаление учётки гасят её сессии).
- `/api/launcher/admin/...` — контракт лаунчера v2 (`core/admin.rs`): онлайн,
  объявления, роли, новости. Тоже под токеном админа.
- `/api/launcher/economy/...` — экономика игрока: личность проверяется по
  JWT-токену Ely.by (`ely_auth`), баланс и кейсы считает сервер.

Валюта хранится только здесь (SQLite `data/admin.db`); лаунчер — экран.
"""
import base64
import binascii
import hashlib
import hmac
import io
import json
import os
import random
import re
import secrets
import threading
import time
from collections import deque

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

import ely_auth
import security
import store
import theme_editor
import totp

BASE_DIR = os.path.dirname(__file__)
PASSWORD_FILE = os.getenv("ADMIN_PASSWORD_FILE", os.path.join(BASE_DIR, "admin_password.txt"))
CASES_FILE = os.getenv("ADMIN_CASES_FILE", os.path.join(BASE_DIR, "data", "cases.json"))
# Секрет 2FA (существование файла = 2FA включена) и каталог косметики.
TOTP_FILE = os.getenv("ADMIN_TOTP_FILE", os.path.join(BASE_DIR, "data", "totp.key"))
COSMETICS_FILE = os.getenv("ADMIN_COSMETICS_FILE", os.path.join(BASE_DIR, "data", "cosmetics.json"))
COSMETICS_DIR = os.getenv("ADMIN_COSMETICS_DIR", os.path.join(BASE_DIR, "data", "cosmetics"))
# Публичный адрес API для картинок косметики (лаунчер ходит через домен).
PUBLIC_API_BASE = os.getenv("PUBLIC_API_BASE", "https://fenixcraft.ru/api/launcher")
TOKEN_TTL_SECONDS = 12 * 3600
TOKEN_DOMAIN = "fenix-admin-panel"
LOGIN_LIMIT = 8
LOGIN_WINDOW_SECONDS = 300
# Монеты за вход и пауза между выдачами (по умолчанию раз в сутки).
DAILY_COINS = int(os.getenv("DAILY_COINS", "250"))
DAILY_COOLDOWN_SECONDS = int(os.getenv("DAILY_COOLDOWN_SECONDS", str(24 * 3600)))
ONLINE_SECONDS = 300
MAX_DELTA = 1_000_000
CODE_RE = re.compile(r"^[A-Za-z0-9_-]{3,32}$")
COSMETIC_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,31}$")
COSMETIC_KINDS = ("avatar", "background", "frame", "icon")
COSMETIC_RARITIES = ("common", "rare", "epic", "legendary")
MAX_COSMETIC_IMAGE_BYTES = 512 * 1024
ROLES = ("helper", "builder", "modder", "tester", "creator", "admin")
# Картинки ивентов: файл в data/events/ (записываемый том), раздаётся через
# /events/{id}/image. Мост наград на VDS ходит за предметами по токену.
EVENTS_DIR = os.getenv("ADMIN_EVENTS_DIR", os.path.join(BASE_DIR, "data", "events"))
# Баннеры новостей: файл в data/news/, раздаётся через /news/{id}/image.
NEWS_DIR = os.getenv("ADMIN_NEWS_DIR", os.path.join(BASE_DIR, "data", "news"))
MAX_EVENT_IMAGE_BYTES = 4 * 1024 * 1024
EVENTS_BRIDGE_TOKEN = os.getenv("EVENTS_BRIDGE_TOKEN", "")

# Записные эндпоинты экономики: не больше 120 запросов в минуту с адреса.
_write_limiter = security.RateLimiter(120, 60.0)
# Обращения: не больше 10 с адреса в минуту.
_feedback_limiter = security.RateLimiter(10, 60.0)
# Сброс пароля по одноразовой ссылке: ссылка живёт 30 минут, попыток — 10 в 5 минут.
RESET_TOKEN_TTL_SECONDS = 30 * 60
_reset_limiter = security.RateLimiter(10, 300.0)
# Журнал безопасности: храним последние записи, старшие удаляются.
SECURITY_EVENTS_KEEP = 5000
_attempts: dict = {}
_attempts_lock = threading.Lock()

panel_router = APIRouter(prefix="/api/launcher/panel")
router = APIRouter(prefix="/api/launcher/admin")
economy_router = APIRouter(prefix="/api/launcher/economy")
public_router = APIRouter(prefix="/api/launcher")

# Кейсы по умолчанию; файл data/cases.json на сервере переопределяет список.
DEFAULT_CASES = {
    "cases": [
        {
            "id": "starter",
            "title": "Кейс искра",
            "desc": "Небольшие награды за монеты.",
            "cost": 100,
            "prizes": [
                {"kind": "coins", "amount": 50, "weight": 40, "label": "50 FT"},
                {"kind": "coins", "amount": 100, "weight": 25, "label": "100 FT"},
                {"kind": "coins", "amount": 200, "weight": 20, "label": "200 FT"},
                {"kind": "coins", "amount": 500, "weight": 10, "label": "500 FT"},
                {"kind": "coins", "amount": 1000, "weight": 5, "label": "1000 FT"},
            ],
        },
        {
            "id": "premium",
            "title": "Кейс феникс",
            "desc": "Крупные монеты и шанс на(cos)метику.",
            "cost": 500,
            "prizes": [
                {"kind": "coins", "amount": 200, "weight": 35, "label": "200 FT"},
                {"kind": "coins", "amount": 500, "weight": 30, "label": "500 FT"},
                {"kind": "coins", "amount": 1000, "weight": 20, "label": "1000 FT"},
                {"kind": "coins", "amount": 2500, "weight": 10, "label": "2500 FT"},
                {"kind": "item", "itemKey": "avatar:phoenix", "weight": 4, "label": "Аватар: феникс"},
                {"kind": "item", "itemKey": "background:nebula", "weight": 1, "label": "Фон: туманность"},
            ],
        },
    ]
}


# ---------------------------------------------------------------------------
# Токен администратора (парольный файл + HMAC, как в редакторе тем)
# ---------------------------------------------------------------------------


def _read_password() -> str:
    """Первый непустой некомментарный ряд файла. Пустой файл = вход запрещён."""
    try:
        with open(PASSWORD_FILE, "r", encoding="utf-8") as handle:
            for line in handle:
                value = line.strip()
                if value and not value.startswith("#"):
                    return value
    except OSError:
        return ""
    return ""


def _sign(password: str, expires: int) -> str:
    message = f"{TOKEN_DOMAIN}:{expires}".encode("ascii")
    return hmac.new(password.encode("utf-8"), message, hashlib.sha256).hexdigest()


# ---------------------------------------------------------------------------
# Пароли дополнительных администраторов (PBKDF2) и серверные сессии
# ---------------------------------------------------------------------------

PBKDF2_ROUNDS = 120_000


def _hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), PBKDF2_ROUNDS)
    return f"pbkdf2${salt}${digest.hex()}"


def _verify_password(password: str, stored: str) -> bool:
    scheme, _, rest = stored.partition("$")
    salt, _, digest = rest.partition("$")
    if scheme != "pbkdf2" or not salt or not digest:
        return False
    try:
        calc = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), PBKDF2_ROUNDS)
    except ValueError:
        return False
    return hmac.compare_digest(calc.hex(), digest)


def _master_matches(entered: str, stored: str) -> bool:
    """Главный пароль: файл может хранить и открытый текст (старый формат), и pbkdf2-хэш."""
    if stored.startswith("pbkdf2$"):
        return _verify_password(entered, stored)
    return hmac.compare_digest(entered.encode("utf-8"), stored.encode("utf-8"))


def _write_password_file(value: str) -> None:
    """Атомарно записывает новый главный пароль (хэш) в ADMIN_PASSWORD_FILE."""
    tmp = PASSWORD_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write(f"# Главный пароль админ-панели (PBKDF2-хэш; формат pbkdf2$соль$хэш).\n{value}\n")
    os.replace(tmp, PASSWORD_FILE)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _log_security(address: str, event: str, detail: str = "") -> None:
    """Пишет событие в журнал безопасности (неудачные входы, лимиты, сбросы паролей).

    Ошибка записи журнала не должна ломать основной поток — глотаем и живём дальше.
    """
    try:
        with store.connect() as conn:
            conn.execute(
                "INSERT INTO security_events(ts, address, event, detail) VALUES(?, ?, ?, ?)",
                (store.now(), (address or "")[:64], event[:64], detail[:200]),
            )
            conn.execute(
                "DELETE FROM security_events WHERE id <= "
                "(SELECT MAX(id) - ? FROM security_events)",
                (SECURITY_EVENTS_KEEP,),
            )
    except Exception:  # noqa: BLE001 — журнал не критичен для работы панели.
        pass


def _sweep_sessions(conn) -> None:
    conn.execute("DELETE FROM admin_sessions WHERE expires <= ?", (int(time.time()),))


def _create_session(subject: str, expires: int, pass_hash: str = "", master_sig: str = "") -> str:
    token = secrets.token_urlsafe(32)
    with store.connect() as conn:
        _sweep_sessions(conn)
        conn.execute(
            "INSERT INTO admin_sessions(token_hash, subject, pass_hash, master_sig, created, expires)"
            " VALUES(?, ?, ?, ?, ?, ?)",
            (_token_hash(token), subject, pass_hash, master_sig, store.now(), expires),
        )
    return token


def _kill_sessions(subject: str) -> None:
    """Гасит сессии учётки: смена пароля, выключение и удаление админа."""
    with store.connect() as conn:
        conn.execute("DELETE FROM admin_sessions WHERE subject = ?", (subject,))


def _session_identity(token: str):
    """Сессия -> {"subject", "login"} или None.

    Сессия гасится, если истекла, сменился пароль главного администратора
    (сверка подписи), сменился/выключен/удалён пароль доп. администратора.
    """
    if not token:
        return None
    with store.connect() as conn:
        _sweep_sessions(conn)
        row = conn.execute(
            "SELECT subject, pass_hash, master_sig, expires FROM admin_sessions WHERE token_hash = ?",
            (_token_hash(token),),
        ).fetchone()
        if not row or row["expires"] <= int(time.time()):
            return None
        subject = row["subject"]
        if subject == "master":
            password = _read_password()
            if not password or not hmac.compare_digest(row["master_sig"], _sign(password, row["expires"])):
                return None
            return {"subject": "master", "login": "master"}
        user = conn.execute(
            "SELECT login, pass_hash, active FROM admin_users WHERE id = ?", (subject[1:],)
        ).fetchone()
        if not user or not user["active"] or not hmac.compare_digest(user["pass_hash"], row["pass_hash"]):
            return None
        return {"subject": subject, "login": user["login"]}


def _allow_login(address: str) -> tuple[bool, int]:
    """Попытка входа разрешена? Если нет — через сколько секунд откроется окно.

    Окно скользящее (LOGIN_WINDOW_SECONDS): старые попытки «выдыхают», и когда
    в окне остаётся меньше LOGIN_LIMIT записей, вход снова работает.
    """
    now = time.monotonic()
    with _attempts_lock:
        recent = _attempts.setdefault(address, deque())
        while recent and now - recent[0] > LOGIN_WINDOW_SECONDS:
            recent.popleft()
        if len(recent) >= LOGIN_LIMIT:
            wait = int(LOGIN_WINDOW_SECONDS - (now - recent[0])) + 1
            return False, max(wait, 1)
        recent.append(now)
        if len(_attempts) > 10000:
            _attempts.clear()
    return True, 0


def _admin_token_from(request: Request) -> str:
    header = request.headers.get("authorization", "")
    token = header[7:].strip() if header.lower().startswith("bearer ") else ""
    return token or request.headers.get("x-admin-token", "").strip()


def require_admin(request: Request) -> dict:
    """Зависимость FastAPI: пускать только с действующей сессией админа.

    Возвращает личность {"subject": "master" | "u<id>", "login": ...}.
    """
    if not _read_password():
        raise HTTPException(status_code=503, detail="Пароль админ-панели не задан на сервере.")
    identity = _session_identity(_admin_token_from(request))
    if not identity:
        raise HTTPException(status_code=401, detail="Сессия истекла — введите пароль заново.")
    return identity


def _require_master(identity: dict) -> None:
    """Управление учётками админов — только главному администратору."""
    if identity["subject"] != "master":
        raise HTTPException(status_code=403, detail="Доступно только главному администратору.")


def _client_address(request: Request) -> str:
    return security.client_address(request)


def init_db() -> None:
    store.init()


# ---------------------------------------------------------------------------
# Личность игрока (экономика)
# ---------------------------------------------------------------------------


def current_player(request: Request) -> dict:
    """Игрок по токену Ely.by или нику пиратки: проверить и обновить присутствие."""
    ident = ely_auth.resolve_identity(request)
    with store.connect() as conn:
        _sweep_expired_bans(conn)
        return store.player_row(conn, store.upsert_player(
            conn, ident["elyId"], ident["username"],
            ip=_client_address(request), account=ident["account"],
        ))


def _sweep_expired_bans(conn) -> None:
    """Снять истёкшие баны, чтобы они не висели в статистике и не мешали игроку."""
    conn.execute(
        "UPDATE players SET banned = 0, ban_reason = '', ban_expires = 0 "
        "WHERE banned = 1 AND ban_expires > 0 AND ban_expires <= ?",
        (store.now(),),
    )


def _allow_write(request: Request) -> None:
    if not _write_limiter.allow(_client_address(request)):
        raise HTTPException(status_code=429, detail="Слишком много запросов. Повторите позже.")


def _active_notices(conn, scope: str = "all") -> list:
    ts = store.now()
    rows = conn.execute(
        "SELECT id, scope, message, expires, created FROM notices "
        "WHERE expires = 0 OR expires > ? ORDER BY created DESC LIMIT 20",
        (ts,),
    ).fetchall()
    return [dict(row) for row in rows]


def _daily_ready(conn, ely_id: str) -> int:
    """Секунд до следующего ежедневного бонуса (0 — можно брать)."""
    row = conn.execute(
        "SELECT MAX(created) AS last FROM transactions WHERE ely_id = ? AND kind = 'daily'",
        (ely_id,),
    ).fetchone()
    last = int(row["last"] or 0)
    wait = last + DAILY_COOLDOWN_SECONDS - store.now()
    return max(0, wait)


def load_cases() -> list:
    """Кейсы: файл data/cases.json на сервере или встроенный список."""
    try:
        with open(CASES_FILE, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        cases = data.get("cases") if isinstance(data, dict) else None
        if isinstance(cases, list) and cases:
            return cases
    except (OSError, ValueError):
        pass
    return DEFAULT_CASES["cases"]


# ---------------------------------------------------------------------------
# Модели запросов
# ---------------------------------------------------------------------------


class LoginRequest(BaseModel):
    password: str = Field(max_length=256)
    # Код 2FA (6 цифр); обязателен, если секрет настроен на сервере.
    code: str = Field(default="", max_length=16)
    # Логин доп. администратора; пусто — вход под главным паролем (ADMIN_PASSWORD_FILE).
    login: str = Field(default="", max_length=64)


class AdminUserCreateRequest(BaseModel):
    login: str = Field(min_length=3, max_length=32, pattern="^[a-z0-9_.-]+$")
    password: str = Field(min_length=10, max_length=256)


class AdminUserPasswordRequest(BaseModel):
    password: str = Field(min_length=10, max_length=256)


class AdminUserActiveRequest(BaseModel):
    active: bool


class MasterPasswordRequest(BaseModel):
    current: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=10, max_length=256)


class AdminResetRequest(BaseModel):
    """Смена пароля доп. админа по одноразовой ссылке (ссылку выдаёт master)."""
    token: str = Field(min_length=16, max_length=128)
    password: str = Field(min_length=10, max_length=256)


class TwoFaQrRequest(BaseModel):
    secret: str = Field(max_length=64)


class TwoFaConfirmRequest(BaseModel):
    password: str = Field(max_length=256)
    secret: str = Field(default="", max_length=64)
    code: str = Field(default="", max_length=16)


class TwoFaDisableRequest(BaseModel):
    password: str = Field(max_length=256)
    code: str = Field(default="", max_length=16)


class CasesSaveRequest(BaseModel):
    cases: list[dict] = Field(max_length=20)


class CosmeticRequest(BaseModel):
    id: str = Field(max_length=32)
    kind: str = Field(pattern="^(avatar|background|frame|icon)$")
    title: str = Field(min_length=1, max_length=60)
    price: int = Field(default=0, ge=0, le=MAX_DELTA)
    rarity: str = Field(default="common", max_length=16)
    # PNG в base64 (без data: URI); пустая строка — оставить текущую картинку.
    image: str = Field(default="", max_length=MAX_COSMETIC_IMAGE_BYTES * 2)


class BuyRequest(BaseModel):
    itemKey: str = Field(min_length=3, max_length=96)


class BalanceRequest(BaseModel):
    delta: int = Field(ge=-MAX_DELTA, le=MAX_DELTA)
    reason: str = Field(min_length=3, max_length=200)


class CoinGrantRequest(BaseModel):
    """Ручная выдача/снятие монет со вкладки «Монеты»: цель — ник или launcher id."""
    target: str = Field(min_length=2, max_length=64)
    amount: int = Field(ge=-MAX_DELTA, le=MAX_DELTA)
    reason: str = Field(min_length=3, max_length=200)


class GiftRequest(BaseModel):
    kind: str = Field(pattern="^(coins|item)$")
    amount: int = Field(default=0, ge=-MAX_DELTA, le=MAX_DELTA)
    itemKey: str = Field(default="", max_length=96)
    qty: int = Field(default=1, ge=1, le=99)
    message: str = Field(default="", max_length=200)


class BanRequest(BaseModel):
    banned: bool
    reason: str = Field(default="", max_length=200)
    # Срок бана в часах: 0 — бессрочный.
    hours: int = Field(default=0, ge=0, le=24 * 365 * 10)


class RegisterRequest(BaseModel):
    launcherId: str = Field(min_length=8, max_length=64)
    version: str = Field(default="", max_length=32)
    # Краткая информация о ПК установки (ОС, разрядность, железо) — для админки.
    pc: str = Field(default="", max_length=200)


class LauncherBanRequest(BaseModel):
    """Бан/разбан установки лаунчера по launcher-ID и/или нику игрока."""

    launcherId: str = Field(default="", max_length=64)
    username: str = Field(default="", max_length=32)
    banned: bool
    reason: str = Field(default="", max_length=200)
    # Срок бана в часах: 0 — бессрочный.
    hours: int = Field(default=0, ge=0, le=24 * 365 * 10)


class RoleSetRequest(BaseModel):
    name: str = Field(min_length=2, max_length=32)
    roles: list[str] = Field(default_factory=list, max_length=16)


class PromoRequest(BaseModel):
    code: str = Field(min_length=3, max_length=32)
    rewardKind: str = Field(default="coins", pattern="^(coins|item)$")
    rewardAmount: int = Field(default=0, ge=0, le=MAX_DELTA)
    itemKey: str = Field(default="", max_length=96)
    maxUses: int = Field(default=0, ge=0, le=1_000_000)
    perAccount: bool = True
    expiresHours: int = Field(default=0, ge=0, le=24 * 365)
    active: bool = True


class NoticeRequest(BaseModel):
    id: int | None = None
    scope: str = Field(default="all", max_length=16)
    message: str = Field(min_length=1, max_length=500)
    hours: int = Field(default=0, ge=0, le=24 * 365)


class NewsRequest(BaseModel):
    id: int | None = None
    kind: str = Field(default="launcher", max_length=16)
    title: str = Field(min_length=1, max_length=120)
    text: str = Field(min_length=1, max_length=4000)


class EventRequest(BaseModel):
    id: int | None = None
    title: str = Field(min_length=1, max_length=120)
    subtitle: str = Field(default="", max_length=200)
    text: str = Field(default="", max_length=4000)
    prizeCoins: int = Field(default=0, ge=0, le=10_000_000)
    # ID предмета Minecraft для выдачи на игровом сервере (пусто = только монеты).
    prizeItem: str = Field(default="", max_length=64, pattern=r"^[A-Za-z0-9_:./-]*$")
    prizeQty: int = Field(default=1, ge=0, le=64)
    active: bool = True


class EventImageRequest(BaseModel):
    # base64 картинки, опционально с data:-префиксом (data:image/png;base64,...).
    data: str = Field(min_length=16, max_length=6_000_000)


class EventPrizeRequest(BaseModel):
    elyId: str = Field(min_length=8, max_length=64)


class EventItemsDoneRequest(BaseModel):
    token: str = Field(min_length=8, max_length=200)
    items: list[dict] = Field(default_factory=list, max_length=200)


class FeedbackRequest(BaseModel):
    kind: str = Field(default="other", max_length=16)
    text: str = Field(min_length=3, max_length=4000)
    contact: str = Field(default="", max_length=120)
    username: str = Field(default="", max_length=32)
    launcherId: str = Field(default="", max_length=64)
    ticketId: int = Field(default=0, ge=0)


class FeedbackUpdateRequest(BaseModel):
    done: bool | None = None
    reply: str | None = Field(default=None, max_length=4000)


class PromoRedeemRequest(BaseModel):
    code: str = Field(min_length=3, max_length=32)


class CaseOpenRequest(BaseModel):
    caseId: str = Field(max_length=32)


class PingRequest(BaseModel):
    version: str = Field(default="", max_length=32)


# ---------------------------------------------------------------------------
# Панель: вход и статистика
# ---------------------------------------------------------------------------


@panel_router.post("/login")
def panel_login(payload: LoginRequest, request: Request):
    address = _client_address(request)
    allowed, retry_after = _allow_login(address)
    if not allowed:
        _log_security(address, "login_rate_limited", f"retry_after={retry_after}s")
        raise HTTPException(status_code=429,
                            detail=f"Слишком много попыток входа. Повторите через {retry_after} с.")
    password = _read_password()
    if not password:
        raise HTTPException(status_code=503, detail="Пароль админ-панели не задан на сервере.")
    login = (payload.login or "").strip().lower()
    if login:
        # Доп. администратор: свой логин и пароль (хэш в БД), 2FA — общая серверная.
        with store.connect() as conn:
            user = conn.execute("SELECT * FROM admin_users WHERE login = ?", (login,)).fetchone()
        if not user or not user["active"] or not _verify_password(payload.password, user["pass_hash"]):
            _log_security(address, "admin_login_failed", f"login={login[:64]}")
            raise HTTPException(status_code=401, detail="Неверный логин или пароль.")
        subject, pass_hash = f"u{user['id']}", user["pass_hash"]
    else:
        if not _master_matches(payload.password, password):
            _log_security(address, "master_login_failed", "")
            raise HTTPException(status_code=401, detail="Неверный пароль.")
        subject, pass_hash = "master", ""
    # Второй фактор: если секрет 2FA настроен на сервере — без кода пускаем нельзя.
    secret = totp.read_secret(TOTP_FILE)
    if secret:
        if not payload.code.strip():
            # Код не введён: отдельный статус, чтобы клиент показал поле 2FA.
            _log_security(address, "2fa_code_missing", subject)
            raise HTTPException(status_code=403, detail="Введите код из приложения-аутентификатора.")
        if not totp.verify(secret, payload.code):
            _log_security(address, "2fa_failed", subject)
            raise HTTPException(status_code=401, detail="Неверный код 2FA.")
    _log_security(address, "login_ok", subject)
    expires = int(time.time()) + TOKEN_TTL_SECONDS
    master_sig = _sign(password, expires) if subject == "master" else ""
    token = _create_session(subject, expires, pass_hash=pass_hash, master_sig=master_sig)
    return {
        "token": token,
        "expiresAt": expires * 1000,
        "twoFa": bool(secret),
        "subject": subject,
        "login": "master" if subject == "master" else login,
    }


@panel_router.get("/me")
def panel_me(identity: dict = Depends(require_admin)):
    """Кто вошёл: главный администратор или логин доп. учётки."""
    return identity


@panel_router.post("/logout")
def panel_logout(request: Request, _: dict = Depends(require_admin)):
    """Убить текущую сессию (кнопка «Выйти»)."""
    with store.connect() as conn:
        conn.execute(
            "DELETE FROM admin_sessions WHERE token_hash = ?", (_token_hash(_admin_token_from(request)),)
        )
    return {"success": True}


# ---------------------------------------------------------------------------
# Учётки администраторов (выдача доступа доверенным лицам) — только master
# ---------------------------------------------------------------------------


@panel_router.get("/admins")
def panel_admins_list(identity: dict = Depends(require_admin)):
    _require_master(identity)
    with store.connect() as conn:
        rows = conn.execute("SELECT id, login, active, created FROM admin_users ORDER BY id").fetchall()
    return {"admins": [dict(row) for row in rows]}


@panel_router.post("/admins")
def panel_admins_create(payload: AdminUserCreateRequest, identity: dict = Depends(require_admin)):
    _require_master(identity)
    login = payload.login.strip().lower()
    with store.connect() as conn:
        if conn.execute("SELECT 1 FROM admin_users WHERE login = ?", (login,)).fetchone():
            raise HTTPException(status_code=409, detail="Такой логин уже есть.")
        conn.execute(
            "INSERT INTO admin_users(login, pass_hash, active, created) VALUES(?, ?, 1, ?)",
            (login, _hash_password(payload.password), store.now()),
        )
        row = conn.execute(
            "SELECT id, login, active, created FROM admin_users WHERE login = ?", (login,)
        ).fetchone()
    return {"success": True, "admin": dict(row)}


@panel_router.post("/admins/{user_id}/password")
def panel_admins_password(
    user_id: int, payload: AdminUserPasswordRequest, identity: dict = Depends(require_admin)
):
    _require_master(identity)
    with store.connect() as conn:
        if not conn.execute("SELECT 1 FROM admin_users WHERE id = ?", (user_id,)).fetchone():
            raise HTTPException(status_code=404, detail="Администратор не найден.")
        conn.execute(
            "UPDATE admin_users SET pass_hash = ? WHERE id = ?",
            (_hash_password(payload.password), user_id),
        )
    _kill_sessions(f"u{user_id}")
    return {"success": True}


@panel_router.post("/admins/{user_id}/reset-link")
def panel_admins_reset_link(
    user_id: int, request: Request, identity: dict = Depends(require_admin)
):
    """Master выдаёт одноразовую ссылку сброса пароля доп. админу.

    Ссылка живёт RESET_TOKEN_TTL_SECONDS, действует один раз; сам токен в БД
    хранится хэшем. Предыдущие невыданные ссылки этого админа гасятся.
    """
    _require_master(identity)
    address = security.client_address(request)
    with store.connect() as conn:
        if not conn.execute("SELECT 1 FROM admin_users WHERE id = ?", (user_id,)).fetchone():
            raise HTTPException(status_code=404, detail="Администратор не найден.")
        conn.execute("DELETE FROM admin_reset_tokens WHERE user_id = ? AND used = 0", (user_id,))
        token = secrets.token_urlsafe(32)
        expires = store.now() + RESET_TOKEN_TTL_SECONDS
        conn.execute(
            "INSERT INTO admin_reset_tokens(user_id, token_hash, created, expires, used)"
            " VALUES(?, ?, ?, ?, 0)",
            (user_id, _token_hash(token), store.now(), expires),
        )
    _log_security(address, "reset_link_issued", f"user_id={user_id} by={identity['login']}")
    base = str(request.base_url).rstrip("/")
    return {
        "token": token,
        "link": f"{base}/api/launcher/panel/ui?reset={token}",
        "expiresIn": RESET_TOKEN_TTL_SECONDS,
    }


@public_router.post("/panel/reset-password")
def public_reset_password(payload: AdminResetRequest, request: Request):
    """Смена пароля доп. админа по одноразовой ссылке (публичный, с лимитом)."""
    address = security.client_address(request)
    if not _reset_limiter.allow(address):
        raise HTTPException(status_code=429, detail="Слишком много попыток. Повторите позже.")
    token_hash = _token_hash(payload.token)
    with store.connect() as conn:
        row = conn.execute(
            "SELECT * FROM admin_reset_tokens WHERE token_hash = ?", (token_hash,)
        ).fetchone()
        now = store.now()
        if not row or row["used"] or row["expires"] <= now:
            _log_security(address, "reset_token_bad", "")
            raise HTTPException(status_code=400, detail="Ссылка недействительна или истекла.")
        user = conn.execute(
            "SELECT id, login, active FROM admin_users WHERE id = ?", (row["user_id"],)
        ).fetchone()
        if not user or not user["active"]:
            raise HTTPException(status_code=400, detail="Учётка неактивна или удалена.")
        conn.execute(
            "UPDATE admin_users SET pass_hash = ? WHERE id = ?",
            (_hash_password(payload.password), row["user_id"]),
        )
        conn.execute("UPDATE admin_reset_tokens SET used = 1 WHERE id = ?", (row["id"],))
    _kill_sessions(f"u{row['user_id']}")
    _log_security(address, "reset_password_done", f"user_id={row['user_id']} login={user['login']}")
    return {"success": True}


@panel_router.post("/master-password")
def panel_master_password(
    payload: MasterPasswordRequest, request: Request, identity: dict = Depends(require_admin)
):
    """Смена главного пароля: новый записывается в файл как PBKDF2-хэш.

    Старые сессии master автоматически гаснут — master_sig считается от значения
    файла, а оно меняется.
    """
    _require_master(identity)
    address = security.client_address(request)
    stored = _read_password()
    if not stored or not _master_matches(payload.current, stored):
        _log_security(address, "master_password_failed", "неверный текущий пароль")
        raise HTTPException(status_code=403, detail="Неверный текущий пароль.")
    if _master_matches(payload.new_password, stored):
        raise HTTPException(status_code=400, detail="Новый пароль совпадает с текущим.")
    _write_password_file(_hash_password(payload.new_password))
    _log_security(address, "master_password_changed", "")
    return {"success": True}


@panel_router.get("/security-events")
def panel_security_events(
    limit: int = 100, _: dict = Depends(require_admin)
):
    """Журнал безопасности: входы, неудачные попытки, лимиты, сбросы паролей."""
    limit = max(1, min(limit, 500))
    with store.connect() as conn:
        rows = conn.execute(
            "SELECT ts, address, event, detail FROM security_events ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return {"events": [dict(row) for row in rows]}


@panel_router.post("/admins/{user_id}/active")
def panel_admins_active(
    user_id: int, payload: AdminUserActiveRequest, identity: dict = Depends(require_admin)
):
    _require_master(identity)
    with store.connect() as conn:
        if not conn.execute("SELECT 1 FROM admin_users WHERE id = ?", (user_id,)).fetchone():
            raise HTTPException(status_code=404, detail="Администратор не найден.")
        conn.execute(
            "UPDATE admin_users SET active = ? WHERE id = ?", (1 if payload.active else 0, user_id)
        )
    if not payload.active:
        _kill_sessions(f"u{user_id}")
    return {"success": True, "active": bool(payload.active)}


@panel_router.delete("/admins/{user_id}")
def panel_admins_delete(user_id: int, identity: dict = Depends(require_admin)):
    _require_master(identity)
    with store.connect() as conn:
        if not conn.execute("SELECT 1 FROM admin_users WHERE id = ?", (user_id,)).fetchone():
            raise HTTPException(status_code=404, detail="Администратор не найден.")
        conn.execute("DELETE FROM admin_users WHERE id = ?", (user_id,))
    _kill_sessions(f"u{user_id}")
    return {"success": True}


# ---------------------------------------------------------------------------
# Двухфакторная аутентификация (TOTP): включение, проверка, отключение
# ---------------------------------------------------------------------------


@panel_router.get("/2fa/status")
def panel_2fa_status(_: None = Depends(require_admin)):
    return {"enabled": bool(totp.read_secret(TOTP_FILE))}


@panel_router.post("/2fa/qrcode")
def panel_2fa_qrcode(payload: TwoFaQrRequest, _: None = Depends(require_admin)):
    """QR-код для otpauth-ссылки (SVG): генерируется на сервере, без PIL."""
    import qrcode
    from qrcode.image.svg import SvgPathImage

    secret = payload.secret.strip().upper().replace(" ", "")
    if not secret or not re.fullmatch(r"[A-Z2-7]{16,64}", secret):
        raise HTTPException(status_code=400, detail="Некорректный секрет.")
    qr = qrcode.QRCode(border=2)
    qr.add_data(totp.otpauth_url(secret))
    qr.make(fit=True)
    buffer = io.BytesIO()
    qr.make_image(image_factory=SvgPathImage).save(buffer)
    return {"svg": buffer.getvalue().decode("utf-8")}


@panel_router.post("/2fa/enroll")
def panel_2fa_enroll(payload: LoginRequest, request: Request):
    """Выдать новый секрет 2FA (ещё не активный). Требует пароль, сам секрет
    включается только после подтверждения кодом (/2fa/confirm)."""
    allowed, retry_after = _allow_login(_client_address(request))
    if not allowed:
        raise HTTPException(status_code=429,
                            detail=f"Слишком много попыток. Повторите через {retry_after} с.")
    password = _read_password()
    if not password or not hmac.compare_digest(payload.password.encode("utf-8"), password.encode("utf-8")):
        raise HTTPException(status_code=401, detail="Неверный пароль.")
    secret = totp.generate_secret()
    return {"secret": secret, "otpauthUrl": totp.otpauth_url(secret)}


@panel_router.post("/2fa/confirm")
def panel_2fa_confirm(payload: TwoFaConfirmRequest, request: Request):
    """Подтвердить настройку: пароль + код из приложения с выданным секретом."""
    allowed, retry_after = _allow_login(_client_address(request))
    if not allowed:
        raise HTTPException(status_code=429,
                            detail=f"Слишком много попыток. Повторите через {retry_after} с.")
    password = _read_password()
    if not password or not hmac.compare_digest(payload.password.encode("utf-8"), password.encode("utf-8")):
        raise HTTPException(status_code=401, detail="Неверный пароль.")
    secret = payload.secret.strip().upper().replace(" ", "")
    if not secret or not totp.verify(secret, payload.code):
        raise HTTPException(status_code=401, detail="Неверный код 2FA — секрет не сохранён.")
    totp.write_secret(TOTP_FILE, secret)
    return {"success": True, "enabled": True}


@panel_router.post("/2fa/disable")
def panel_2fa_disable(payload: TwoFaDisableRequest, request: Request):
    """Выключить 2FA: пароль + действующий код (защита от кражи пароля)."""
    allowed, retry_after = _allow_login(_client_address(request))
    if not allowed:
        raise HTTPException(status_code=429,
                            detail=f"Слишком много попыток. Повторите через {retry_after} с.")
    password = _read_password()
    if not password or not hmac.compare_digest(payload.password.encode("utf-8"), password.encode("utf-8")):
        raise HTTPException(status_code=401, detail="Неверный пароль.")
    secret = totp.read_secret(TOTP_FILE)
    if not secret:
        return {"success": True, "enabled": False}
    if not totp.verify(secret, payload.code):
        raise HTTPException(status_code=401, detail="Неверный код 2FA — 2FA оставлена включённой.")
    totp.remove_secret(TOTP_FILE)
    return {"success": True, "enabled": False}


@panel_router.get("/stats")
def panel_stats(_: None = Depends(require_admin)):
    ts = store.now()
    with store.connect() as conn:
        _sweep_expired_bans(conn)
        totals = conn.execute(
            "SELECT COUNT(*) AS players, COALESCE(SUM(coins), 0) AS coins, "
            "SUM(CASE WHEN banned = 1 THEN 1 ELSE 0 END) AS banned FROM players"
        ).fetchone()
        online = conn.execute(
            "SELECT COUNT(*) AS n FROM players WHERE last_seen >= ?", (ts - ONLINE_SECONDS,)
        ).fetchone()["n"]
        new_today = conn.execute(
            "SELECT COUNT(*) AS n FROM players WHERE first_seen >= ?", (store.day_start(0),)
        ).fetchone()["n"]

        def visits(days: int) -> int:
            since = time.strftime("%Y-%m-%d", time.gmtime(store.day_start(days - 1)))
            return conn.execute(
                "SELECT COUNT(DISTINCT ely_id) AS n FROM player_visits WHERE day >= ?", (since,)
            ).fetchone()["n"]

        versions = [
            {"version": row["launcher_version"], "count": row["n"]}
            for row in conn.execute(
                "SELECT launcher_version, COUNT(*) AS n FROM players "
                "WHERE launcher_version != '' GROUP BY launcher_version ORDER BY n DESC LIMIT 20"
            )
        ]
        tx_today = conn.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(amount), 0) AS total FROM transactions WHERE created >= ?",
            (store.day_start(0),),
        ).fetchone()
        feedback_open = conn.execute("SELECT COUNT(*) AS n FROM feedback WHERE done = 0").fetchone()["n"]
    return {
        "players": totals["players"],
        "coinsTotal": totals["coins"],
        "banned": totals["banned"] or 0,
        "online": online,
        "newToday": new_today,
        "dau": visits(1),
        "wau": visits(7),
        "mau": visits(30),
        "versions": versions,
        "transactionsToday": tx_today["n"],
        "coinsToday": tx_today["total"],
        "feedbackOpen": feedback_open,
        "generatedAt": ts,
    }


@panel_router.get("/players")
def panel_players(q: str = "", limit: int = 50, offset: int = 0,
                  _: None = Depends(require_admin)):
    limit = max(1, min(limit, 200))
    offset = max(0, offset)
    query = f"%{q.strip()}%" if q.strip() else None
    with store.connect() as conn:
        _sweep_expired_bans(conn)
        where = ""
        args: list = []
        if query:
            where = "WHERE username LIKE ? COLLATE NOCASE OR ely_id LIKE ?"
            args = [query, query]
        total = conn.execute(f"SELECT COUNT(*) AS n FROM players {where}", args).fetchone()["n"]
        rows = conn.execute(
            f"SELECT * FROM players {where} ORDER BY last_seen DESC LIMIT ? OFFSET ?",
            (*args, limit, offset),
        ).fetchall()
        players = [store.player_row(conn, row) for row in rows]
    return {"players": players, "total": total}


@panel_router.get("/players/{ely_id}")
def panel_player_card(ely_id: str, _: None = Depends(require_admin)):
    with store.connect() as conn:
        player = store.get_player(conn, ely_id)
        if player is None:
            raise HTTPException(status_code=404, detail="Игрок не найден.")
        transactions = [
            dict(row)
            for row in conn.execute(
                "SELECT id, kind, amount, reason, actor, created, meta FROM transactions "
                "WHERE ely_id = ? ORDER BY id DESC LIMIT 50",
                (ely_id,),
            )
        ]
        inventory = [
            {"itemKey": row["item_key"], "qty": row["qty"], "updated": row["updated"]}
            for row in conn.execute(
                "SELECT item_key, qty, updated FROM inventory WHERE ely_id = ? AND qty > 0 ORDER BY item_key",
                (ely_id,),
            )
        ]
        promos = [
            dict(row)
            for row in conn.execute(
                "SELECT code, created FROM promo_usage WHERE ely_id = ? ORDER BY created DESC",
                (ely_id,),
            )
        ]
    return {
        "player": store.player_row(conn, player),
        "transactions": transactions,
        "inventory": inventory,
        "promos": promos,
    }


@panel_router.post("/players/{ely_id}/balance")
def panel_balance(ely_id: str, payload: BalanceRequest, _: None = Depends(require_admin)):
    if payload.delta == 0:
        raise HTTPException(status_code=400, detail="Изменение должно отличаться от нуля.")
    with store.connect() as conn:
        try:
            coins = store.adjust_coins(
                conn, ely_id, payload.delta, "admin", payload.reason, actor="admin"
            )
        except LookupError:
            raise HTTPException(status_code=404, detail="Игрок не найден.")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    return {"success": True, "coins": coins}


@panel_router.post("/coins/grant")
def panel_coins_grant(payload: CoinGrantRequest, _: None = Depends(require_admin)):
    """Ручная выдача монет игроку с вкладки «Монеты»: цель — ник или launcher id."""
    target = payload.target.strip()
    if not target:
        raise HTTPException(status_code=400, detail="Укажите ник или id игрока.")
    if payload.amount == 0:
        raise HTTPException(status_code=400, detail="Сумма должна отличаться от нуля.")
    with store.connect() as conn:
        player = store.get_player(conn, target)
        if player is None:
            player = store.player_by_name(conn, target)
        if player is None:
            raise HTTPException(status_code=404, detail="Игрок не найден.")
        try:
            coins = store.adjust_coins(
                conn, player["ely_id"], payload.amount, "admin", payload.reason, actor="admin"
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    return {
        "success": True,
        "elyId": player["ely_id"],
        "username": player.get("username", ""),
        "coins": coins,
    }


@panel_router.post("/players/{ely_id}/gift")
def panel_gift(ely_id: str, payload: GiftRequest, _: None = Depends(require_admin)):
    reason = payload.message.strip() or "Подарок от администратора"
    with store.connect() as conn:
        if store.get_player(conn, ely_id) is None:
            raise HTTPException(status_code=404, detail="Игрок не найден.")
        if payload.kind == "coins":
            if payload.amount <= 0:
                raise HTTPException(status_code=400, detail="Количество монет должно быть больше нуля.")
            coins = store.adjust_coins(conn, ely_id, payload.amount, "gift", reason, actor="admin")
            item = None
        else:
            if not payload.itemKey.strip():
                raise HTTPException(status_code=400, detail="Укажите ключ предмета.")
            store.add_item(conn, ely_id, payload.itemKey.strip(), payload.qty, reason, actor="admin")
            coins = store.get_player(conn, ely_id)["coins"]
            item = payload.itemKey.strip()
    return {"success": True, "coins": coins, "item": item}


@panel_router.post("/players/{ely_id}/ban")
def panel_ban(ely_id: str, payload: BanRequest, _: None = Depends(require_admin)):
    with store.connect() as conn:
        if store.get_player(conn, ely_id) is None:
            raise HTTPException(status_code=404, detail="Игрок не найден.")
        expires = store.ban_expired_at(payload.hours, payload.banned)
        conn.execute(
            "UPDATE players SET banned = ?, ban_reason = ?, ban_expires = ? WHERE ely_id = ?",
            (1 if payload.banned else 0,
             payload.reason.strip() if payload.banned else "",
             expires, ely_id),
        )
        # Бан игрока = полная блокировка лаунчера: зеркалим на все его установки.
        conn.execute(
            "UPDATE launchers SET banned = ?, ban_reason = ?, ban_expires = ? WHERE ely_id = ?",
            (1 if payload.banned else 0,
             payload.reason.strip() if payload.banned else "",
             expires, ely_id),
        )
        store.add_transaction(
            conn, ely_id, "ban", 0,
            payload.reason.strip() or ("Блокировка" if payload.banned else "Разблокировка"),
            actor="admin",
        )
    return {"success": True, "banned": payload.banned, "banExpires": expires}


@panel_router.get("/bans")
def panel_bans_list(_: None = Depends(require_admin)):
    """Бан-лист: все забаненные игроки и установки лаунчера (для вкладки «Бан-лист»)."""
    with store.connect() as conn:
        _sweep_expired_bans(conn)
        store.sweep_expired_launcher_bans(conn)
        players = conn.execute(
            "SELECT * FROM players WHERE banned = 1 ORDER BY last_seen DESC LIMIT 500"
        ).fetchall()
        launchers = conn.execute(
            "SELECT * FROM launchers WHERE banned = 1 ORDER BY last_seen DESC LIMIT 500"
        ).fetchall()
    return {
        "players": [dict(row) for row in players],
        "launchers": [dict(row) for row in launchers],
    }


@panel_router.post("/launchers/ban")
def panel_launcher_ban(payload: LauncherBanRequest, _: None = Depends(require_admin)):
    """Забанить/разбанить лаунчер по launcher-ID и/или нику игрока.

    Банится и сама установка (строка launchers), и аккаунт игрока (players),
    если он найден по нику или launcher-ID — блокировка полная.
    """
    launcher_id = payload.launcherId.strip()
    username = payload.username.strip()
    if not launcher_id and not username:
        raise HTTPException(status_code=400, detail="Укажите launcher-ID или ник.")
    expires = store.ban_expired_at(payload.hours, payload.banned)
    reason = payload.reason.strip() if payload.banned else ""
    with store.connect() as conn:
        if launcher_id:
            conn.execute(
                "UPDATE launchers SET banned = ?, ban_reason = ?, ban_expires = ? "
                "WHERE launcher_id = ?",
                (1 if payload.banned else 0, reason, expires, launcher_id),
            )
        if username:
            conn.execute(
                "UPDATE launchers SET banned = ?, ban_reason = ?, ban_expires = ? "
                "WHERE username = ? COLLATE NOCASE",
                (1 if payload.banned else 0, reason, expires, username),
            )
            conn.execute(
                "UPDATE players SET banned = ?, ban_reason = ?, ban_expires = ? "
                "WHERE username = ? COLLATE NOCASE",
                (1 if payload.banned else 0, reason, expires, username),
            )
        if launcher_id:
            # Установка могла зайти под другим ником — банним и её аккаунт.
            row = conn.execute(
                "SELECT ely_id FROM launchers WHERE launcher_id = ?", (launcher_id,)
            ).fetchone()
            if row and row["ely_id"]:
                conn.execute(
                    "UPDATE players SET banned = ?, ban_reason = ?, ban_expires = ? "
                    "WHERE ely_id = ?",
                    (1 if payload.banned else 0, reason, expires, row["ely_id"]),
                )
    return {"success": True, "banned": payload.banned, "banExpires": expires}


def _roles_list() -> dict:
    with store.connect() as conn:
        rows = conn.execute("SELECT username, roles FROM players WHERE roles != '[]'").fetchall()
    holders: dict = {role: [] for role in ROLES}
    for row in rows:
        try:
            roles = json.loads(row["roles"] or "[]")
        except ValueError:
            continue
        for role in roles:
            if role in holders:
                holders[role].append(row["username"])
    return {"roles": list(ROLES), "holders": holders}


@panel_router.get("/roles")
def panel_roles_list(_: None = Depends(require_admin)):
    return _roles_list()


def _role_set(payload: "RoleSetRequest") -> dict:
    unknown = [role for role in payload.roles if role not in ROLES]
    if unknown:
        raise HTTPException(status_code=400, detail=f"Неизвестные роли: {', '.join(unknown)}")
    with store.connect() as conn:
        player = store.player_by_name(conn, payload.name)
        if player is None:
            raise HTTPException(
                status_code=404,
                detail="Игрок не найден — пусть хотя бы раз зайдёт в лаунчер, и повторите.",
            )
        conn.execute(
            "UPDATE players SET roles = ? WHERE ely_id = ?",
            (json.dumps(sorted(set(payload.roles)), ensure_ascii=False), player["ely_id"]),
        )
    return {"success": True, "name": player["username"], "roles": sorted(set(payload.roles))}


@panel_router.post("/roles")
def panel_role_set(payload: RoleSetRequest, _: None = Depends(require_admin)):
    return _role_set(payload)


@panel_router.get("/transactions")
def panel_transactions(q: str = "", limit: int = 50, _: None = Depends(require_admin)):
    limit = max(1, min(limit, 200))
    query = f"%{q.strip()}%" if q.strip() else None
    with store.connect() as conn:
        where, args = ("", [])
        if query:
            where = "WHERE p.username LIKE ? COLLATE NOCASE OR t.reason LIKE ?"
            args = [query, query]
        rows = conn.execute(
            f"SELECT t.id, t.ely_id, t.kind, t.amount, t.reason, t.actor, t.created, t.meta, "
            f"p.username AS player_name FROM transactions t "
            f"LEFT JOIN players p ON p.ely_id = t.ely_id {where} ORDER BY t.id DESC LIMIT ?",
            (*args, limit),
        ).fetchall()
    return {"transactions": [dict(row) for row in rows]}


@panel_router.get("/promo")
def panel_promo_list(_: None = Depends(require_admin)):
    with store.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM promo_codes ORDER BY created DESC LIMIT 200"
        ).fetchall()
    return {"promos": [dict(row) for row in rows]}


@panel_router.post("/promo")
def panel_promo_save(payload: PromoRequest, _: None = Depends(require_admin)):
    code = payload.code.strip().upper()
    if not CODE_RE.fullmatch(code):
        raise HTTPException(status_code=400, detail="Код: 3–32 символа, буквы/цифры/-/_")
    if payload.rewardKind == "coins" and payload.rewardAmount <= 0:
        raise HTTPException(status_code=400, detail="Для монет укажите количество больше нуля.")
    if payload.rewardKind == "item" and not payload.itemKey.strip():
        raise HTTPException(status_code=400, detail="Для предмета укажите ключ.")
    expires = store.now() + payload.expiresHours * 3600 if payload.expiresHours else 0
    with store.connect() as conn:
        conn.execute(
            """INSERT INTO promo_codes(code, reward_kind, reward_amount, item_key, max_uses,
                   per_account, expires, active, created)
               VALUES(?,?,?,?,?,?,?,?,?)
               ON CONFLICT(code) DO UPDATE SET
                 reward_kind = excluded.reward_kind,
                 reward_amount = excluded.reward_amount,
                 item_key = excluded.item_key,
                 max_uses = excluded.max_uses,
                 per_account = excluded.per_account,
                 expires = excluded.expires,
                 active = excluded.active""",
            (code, payload.rewardKind, payload.rewardAmount, payload.itemKey.strip(),
             payload.maxUses, 1 if payload.perAccount else 0, expires,
             1 if payload.active else 0, store.now()),
        )
    return {"success": True, "code": code}


@panel_router.delete("/promo/{code}")
def panel_promo_delete(code: str, _: None = Depends(require_admin)):
    with store.connect() as conn:
        conn.execute("DELETE FROM promo_codes WHERE code = ?", (code.strip().upper(),))
    return {"success": True}


@panel_router.get("/feedback")
def panel_feedback_list(done: int | None = None, _: None = Depends(require_admin)):
    where, args = ("", [])
    if done in (0, 1):
        where, args = "WHERE done = ?", [done]
    with store.connect() as conn:
        rows = conn.execute(
            f"SELECT * FROM feedback {where} ORDER BY created DESC LIMIT 200", args
        ).fetchall()
    return {"feedback": [dict(row) for row in rows]}


@panel_router.post("/feedback/{feedback_id}")
def panel_feedback_update(feedback_id: int, payload: FeedbackUpdateRequest,
                          _: None = Depends(require_admin)):
    with store.connect() as conn:
        row = conn.execute("SELECT id FROM feedback WHERE id = ?", (feedback_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Обращение не найдено.")
        if payload.done is not None:
            conn.execute("UPDATE feedback SET done = ? WHERE id = ?", (1 if payload.done else 0, feedback_id))
        if payload.reply is not None:
            conn.execute("UPDATE feedback SET reply = ? WHERE id = ?", (payload.reply, feedback_id))
    return {"success": True}


# ---------------------------------------------------------------------------
# Кейсы и каталог косметики (админ): призы, аватарки, фоны, рамки
# ---------------------------------------------------------------------------


def _validate_cases(cases: list) -> list:
    """Принять только корректные кейсы: id, цена, prizes с весами."""
    cleaned: list = []
    seen: set = set()
    for case in cases:
        case_id = str(case.get("id") or "").strip()
        if not re.fullmatch(r"[a-z0-9_-]{2,32}", case_id) or case_id in seen:
            raise HTTPException(status_code=400, detail=f"Некорректный id кейса: {case_id!r}")
        seen.add(case_id)
        title = str(case.get("title") or "").strip()[:60]
        if not title:
            raise HTTPException(status_code=400, detail=f"У кейса «{case_id}» нет названия.")
        try:
            cost = max(0, int(case.get("cost") or 0))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail=f"Некорректная цена кейса «{case_id}».")
        prizes = []
        for prize in case.get("prizes") or []:
            kind = str(prize.get("kind") or "coins")
            if kind not in ("coins", "item"):
                raise HTTPException(status_code=400, detail=f"Приз кейса «{case_id}»: неверный kind.")
            try:
                weight = max(1, int(prize.get("weight") or 1))
            except (TypeError, ValueError):
                weight = 1
            entry = {"kind": kind, "weight": weight,
                     "label": str(prize.get("label") or "")[:60]}
            if kind == "coins":
                try:
                    entry["amount"] = max(0, int(prize.get("amount") or 0))
                except (TypeError, ValueError):
                    entry["amount"] = 0
                if entry["amount"] <= 0:
                    raise HTTPException(status_code=400, detail=f"Приз кейса «{case_id}»: монеты = 0.")
            else:
                key = str(prize.get("itemKey") or prize.get("item_key") or "").strip()[:96]
                if not key:
                    raise HTTPException(status_code=400, detail=f"Приз кейса «{case_id}»: нет itemKey.")
                entry["itemKey"] = key
            prizes.append(entry)
        if not prizes:
            raise HTTPException(status_code=400, detail=f"В кейсе «{case_id}» нет призов.")
        cleaned.append({
            "id": case_id,
            "title": title,
            "desc": str(case.get("desc") or "")[:200],
            "cost": cost,
            "prizes": prizes,
        })
    if not cleaned:
        raise HTTPException(status_code=400, detail="Список кейсов пуст — хотя бы один нужен.")
    return cleaned


def _save_cases(cases: list) -> None:
    directory = os.path.dirname(CASES_FILE)
    if directory:
        os.makedirs(directory, exist_ok=True)
    tmp = CASES_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump({"cases": cases}, handle, ensure_ascii=False, indent=1)
    os.replace(tmp, CASES_FILE)


@panel_router.get("/cases")
def panel_cases_get(_: None = Depends(require_admin)):
    return {"cases": load_cases(), "default": False,
            "file": os.path.basename(CASES_FILE)}


@panel_router.post("/cases")
def panel_cases_save(payload: CasesSaveRequest, _: None = Depends(require_admin)):
    cases = _validate_cases(payload.cases)
    _save_cases(cases)
    return {"success": True, "count": len(cases)}


# --- Каталог косметики: метаданные в data/cosmetics.json, картинки в data/cosmetics/ ---


def _cosmetics_items() -> list:
    try:
        with open(COSMETICS_FILE, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        items = data.get("items") if isinstance(data, dict) else None
        return items if isinstance(items, list) else []
    except (OSError, ValueError):
        return []


def _cosmetics_url(item: dict) -> str:
    image = str(item.get("image") or "")
    return f"{PUBLIC_API_BASE}/cosmetics/{image}" if image else ""


@panel_router.get("/cosmetics")
def panel_cosmetics_list(_: None = Depends(require_admin)):
    items = [_cosmetics_row(item) for item in _cosmetics_items()]
    return {"items": items, "kinds": list(COSMETIC_KINDS), "rarities": list(COSMETIC_RARITIES)}


def _cosmetics_row(item: dict) -> dict:
    return {
        "id": item.get("id", ""),
        "kind": item.get("kind", ""),
        "title": item.get("title", ""),
        "price": int(item.get("price") or 0),
        "rarity": item.get("rarity", "common"),
        "image": item.get("image", ""),
        "imageUrl": _cosmetics_url(item),
        "itemKey": f"{item.get('kind', '')}:{item.get('id', '')}",
    }


@panel_router.post("/cosmetics")
def panel_cosmetic_save(payload: CosmeticRequest, _: None = Depends(require_admin)):
    item_id = payload.id.strip().lower()
    if not COSMETIC_ID_RE.fullmatch(item_id):
        raise HTTPException(status_code=400, detail="id: 2–32 символа, строчные буквы/цифры/-/_")
    if payload.rarity not in COSMETIC_RARITIES:
        raise HTTPException(status_code=400, detail=f"Редкость: {'/'.join(COSMETIC_RARITIES)}")
    items = _cosmetics_items()
    index = next((i for i, item in enumerate(items) if item.get("id") == item_id), None)
    image_name = str(items[index].get("image") or "") if index is not None else ""
    if payload.image.strip():
        raw = payload.image.strip()
        if "," in raw and raw[:5] == "data:":
            raw = raw.split(",", 1)[1]
        try:
            blob = base64.b64decode(raw, validate=True)
        except (binascii.Error, ValueError):
            raise HTTPException(status_code=400, detail="Картинка: некорректный base64.")
        if not blob.startswith(b"\x89PNG"):
            raise HTTPException(status_code=400, detail="Картинка: ожидается PNG.")
        if len(blob) > MAX_COSMETIC_IMAGE_BYTES:
            raise HTTPException(status_code=400, detail="Картинка: не больше 512 КБ.")
        os.makedirs(COSMETICS_DIR, exist_ok=True)
        image_name = f"{item_id}.png"
        tmp = os.path.join(COSMETICS_DIR, image_name + ".tmp")
        with open(tmp, "wb") as handle:
            handle.write(blob)
        os.replace(tmp, os.path.join(COSMETICS_DIR, image_name))
    entry = {
        "id": item_id,
        "kind": payload.kind,
        "title": payload.title.strip()[:60],
        "price": payload.price,
        "rarity": payload.rarity,
        "image": image_name,
        "created": items[index]["created"] if index is not None else store.now(),
        "updated": store.now(),
    }
    if index is None:
        items.append(entry)
    else:
        items[index] = entry
    directory = os.path.dirname(COSMETICS_FILE)
    if directory:
        os.makedirs(directory, exist_ok=True)
    tmp = COSMETICS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump({"items": items}, handle, ensure_ascii=False, indent=1)
    os.replace(tmp, COSMETICS_FILE)
    return {"success": True, "item": _cosmetics_row(entry)}


@panel_router.delete("/cosmetics/{item_id}")
def panel_cosmetic_delete(item_id: str, _: None = Depends(require_admin)):
    item_id = item_id.strip().lower()
    items = [item for item in _cosmetics_items() if item.get("id") != item_id]
    directory = os.path.dirname(COSMETICS_FILE)
    if directory:
        os.makedirs(directory, exist_ok=True)
    tmp = COSMETICS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump({"items": items}, handle, ensure_ascii=False, indent=1)
    os.replace(tmp, COSMETICS_FILE)
    try:
        os.remove(os.path.join(COSMETICS_DIR, f"{item_id}.png"))
    except OSError:
        pass
    return {"success": True}


# --- Тестовое окно «Темы лаунчера»: то же хранилище, что и у theme_editor,
# но под авторизацией админ-панели. Темы — только оформление, на функционал
# лаунчера не влияют; продажа тем в магазине появится позже.


class ThemeSaveRequest(BaseModel):
    themes: list[dict] = Field(default_factory=list, max_length=theme_editor.MAX_THEMES)


@panel_router.get("/themes")
def panel_themes_list(_: None = Depends(require_admin)):
    return {"themes": theme_editor._theme_index(), "bases": list(theme_editor.EDITABLE_BASES)}


@panel_router.post("/themes")
def panel_themes_save(payload: ThemeSaveRequest, _: None = Depends(require_admin)):
    checked = theme_editor._validate_themes(payload.themes)
    for theme in checked:
        theme_editor._write_theme(theme)
    return {"success": True, "saved": [theme["id"] for theme in checked]}


@panel_router.delete("/themes/{theme_id}")
def panel_theme_delete(theme_id: str, _: None = Depends(require_admin)):
    theme_id = theme_id.strip().lower()
    if not theme_editor.THEME_ID.fullmatch(theme_id) or theme_id == "emerald":
        raise HTTPException(status_code=400, detail="Некорректный идентификатор темы.")
    try:
        os.remove(theme_editor._theme_path(theme_id))
    except FileNotFoundError:
        pass
    return {"success": True}


# ---------------------------------------------------------------------------
# Контракт лаунчера v2 (core/admin.rs)
# ---------------------------------------------------------------------------


@router.get("/online")
def admin_online(_: None = Depends(require_admin)):
    ts = store.now()
    with store.connect() as conn:
        rows = conn.execute(
            "SELECT username, ely_id, account, launcher_id, launcher_version, last_ip, last_seen "
            "FROM players WHERE last_seen >= ? ORDER BY last_seen DESC LIMIT 500",
            (ts - ONLINE_SECONDS,),
        ).fetchall()
    return {
        "players": [
            {
                "name": row["username"],
                "elyId": row["ely_id"],
                "account": row["account"],
                "launcherId": row["launcher_id"],
                "version": row["launcher_version"],
                "ip": row["last_ip"],
                "lastSeen": row["last_seen"],
            }
            for row in rows
        ]
    }


@router.get("/notices")
def admin_notices_list(_: None = Depends(require_admin)):
    with store.connect() as conn:
        rows = conn.execute(
            "SELECT id, scope, message, expires, created FROM notices ORDER BY created DESC LIMIT 50"
        ).fetchall()
    return {"notices": [dict(row) for row in rows]}


@router.post("/notices")
def admin_notice_save(payload: NoticeRequest, _: None = Depends(require_admin)):
    expires = store.now() + payload.hours * 3600 if payload.hours else 0
    with store.connect() as conn:
        if payload.id:
            conn.execute(
                "UPDATE notices SET scope = ?, message = ?, expires = ? WHERE id = ?",
                (payload.scope, payload.message, expires, payload.id),
            )
            notice_id = payload.id
        else:
            cur = conn.execute(
                "INSERT INTO notices(scope, message, expires, created) VALUES(?,?,?,?)",
                (payload.scope, payload.message, expires, store.now()),
            )
            notice_id = int(cur.lastrowid or 0)
    return {"success": True, "id": notice_id}


@router.delete("/notices/{notice_id}")
def admin_notice_remove(notice_id: int, _: None = Depends(require_admin)):
    with store.connect() as conn:
        conn.execute("DELETE FROM notices WHERE id = ?", (notice_id,))
    return {"success": True}


@router.get("/roles")
def admin_roles_get(_: None = Depends(require_admin)):
    return _roles_list()


@router.post("/roles")
def admin_roles_post(payload: RoleSetRequest, _: None = Depends(require_admin)):
    return _role_set(payload)


@router.get("/news")
def admin_news_list(_: None = Depends(require_admin)):
    with store.connect() as conn:
        rows = conn.execute("SELECT * FROM news ORDER BY updated DESC LIMIT 100").fetchall()
    return {"news": [dict(row) for row in rows]}


@router.post("/news")
def admin_news_save(payload: NewsRequest, _: None = Depends(require_admin)):
    ts = store.now()
    with store.connect() as conn:
        if payload.id:
            conn.execute(
                "UPDATE news SET kind = ?, title = ?, text = ?, updated = ? WHERE id = ?",
                (payload.kind, payload.title, payload.text, ts, payload.id),
            )
            news_id = payload.id
        else:
            cur = conn.execute(
                "INSERT INTO news(kind, title, text, created, updated) VALUES(?,?,?,?,?)",
                (payload.kind, payload.title, payload.text, ts, ts),
            )
            news_id = int(cur.lastrowid or 0)
    return {"success": True, "id": news_id}


def _news_image_file(news_id: int, image: str) -> str:
    """Путь к файлу баннера новости; пустая строка, если файла нет."""
    if not image:
        return ""
    path = os.path.join(NEWS_DIR, os.path.basename(image))
    return path if os.path.isfile(path) else ""


@router.post("/news/{news_id}/image")
def admin_news_image(news_id: int, payload: EventImageRequest, _: None = Depends(require_admin)):
    """Загрузить баннер новости (картинка над текстом в ленте лаунчера)."""
    raw, ext = _decode_event_image(payload.data)
    with store.connect() as conn:
        row = conn.execute("SELECT image FROM news WHERE id = ?", (news_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Новость не найдена.")
        os.makedirs(NEWS_DIR, exist_ok=True)
        name = f"news-{news_id}.{ext}"
        with open(os.path.join(NEWS_DIR, name), "wb") as fh:
            fh.write(raw)
        conn.execute(
            "UPDATE news SET image = ?, updated = ? WHERE id = ?", (name, store.now(), news_id)
        )
    old = _news_image_file(news_id, row["image"] or "")
    if old and os.path.basename(old) != name:
        try:
            os.remove(old)
        except OSError:
            pass
    return {"success": True, "imageUrl": f"{PUBLIC_API_BASE}/news/{news_id}/image"}


@router.delete("/news/{news_id}")
def admin_news_delete(news_id: int, _: None = Depends(require_admin)):
    with store.connect() as conn:
        row = conn.execute("SELECT image FROM news WHERE id = ?", (news_id,)).fetchone()
        conn.execute("DELETE FROM news WHERE id = ?", (news_id,))
    old = _news_image_file(news_id, (row["image"] if row else "") or "")
    if old:
        try:
            os.remove(old)
        except OSError:
            pass
    return {"success": True}


# ---------------------------------------------------------------------------
# Ивенты: CRUD админки, публичные карточки, участие, призы и мост наград
# ---------------------------------------------------------------------------


def _event_image_file(event_id: int, image: str) -> str:
    """Путь к файлу картинки ивента; пустая строка, если файла нет."""
    if not image:
        return ""
    path = os.path.join(EVENTS_DIR, os.path.basename(image))
    return path if os.path.isfile(path) else ""


def _event_payload(row, participants: int | None = None, joined: bool | None = None) -> dict:
    """Ряд события для ответа API: bool-флаги и абсолютный URL картинки."""
    data = dict(row)
    data["active"] = bool(data["active"])
    data["imageUrl"] = f"{PUBLIC_API_BASE}/events/{data['id']}/image" if data.get("image") else ""
    if participants is not None:
        data["participants"] = participants
    if joined is not None:
        data["joined"] = joined
    return data


def _decode_event_image(data: str) -> tuple[bytes, str]:
    """Base64 (опционально с data:-префиксом) → (байты, расширение) по магии байтов."""
    payload = data.split(",", 1)[1] if data.startswith("data:") and "," in data else data
    try:
        raw = base64.b64decode(payload.strip(), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Картинка: неверный base64.") from exc
    if not raw:
        raise HTTPException(status_code=400, detail="Картинка: пустой файл.")
    if len(raw) > MAX_EVENT_IMAGE_BYTES:
        raise HTTPException(
            status_code=400, detail=f"Картинка: больше {MAX_EVENT_IMAGE_BYTES // (1024 * 1024)} МБ."
        )
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return raw, "png"
    if raw.startswith(b"\xff\xd8\xff"):
        return raw, "jpg"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return raw, "webp"
    if raw.startswith(b"GIF87d") or raw.startswith(b"GIF89a"):
        return raw, "gif"
    raise HTTPException(
        status_code=400, detail="Картинка: поддерживаются PNG, JPEG, WebP и GIF."
    )


def _require_bridge_token(token: str) -> None:
    """Токен моста наград на VDS; если токен не настроен — раздел выключен."""
    if not EVENTS_BRIDGE_TOKEN:
        raise HTTPException(status_code=503, detail="Мост наград на сервере не настроен.")
    if not hmac.compare_digest(token, EVENTS_BRIDGE_TOKEN):
        raise HTTPException(status_code=403, detail="Неверный токен моста.")


def _identity_or_none(request: Request) -> dict | None:
    """Личность запроса без ошибки: None для анонима (публичные списки)."""
    try:
        return ely_auth.resolve_identity(request)
    except HTTPException:
        return None


@router.get("/events")
def admin_events_list(_: None = Depends(require_admin)):
    with store.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM events ORDER BY created DESC, id DESC LIMIT 100"
        ).fetchall()
        events = []
        for row in rows:
            participants = conn.execute(
                "SELECT COUNT(*) AS n FROM event_joins WHERE event_id = ? AND joined = 1",
                (row["id"],),
            ).fetchone()["n"]
            events.append(_event_payload(row, participants=participants))
    return {"events": events}


@router.post("/events")
def admin_events_save(payload: EventRequest, _: None = Depends(require_admin)):
    ts = store.now()
    with store.connect() as conn:
        if payload.id:
            if conn.execute("SELECT 1 FROM events WHERE id = ?", (payload.id,)).fetchone() is None:
                raise HTTPException(status_code=404, detail="Ивент не найден.")
            conn.execute(
                "UPDATE events SET title = ?, subtitle = ?, text = ?, prize_coins = ?, "
                "prize_item = ?, prize_qty = ?, active = ?, updated = ? WHERE id = ?",
                (
                    payload.title.strip(), payload.subtitle.strip(), payload.text,
                    payload.prizeCoins, payload.prizeItem.strip(), payload.prizeQty,
                    int(payload.active), ts, payload.id,
                ),
            )
            event_id = payload.id
        else:
            cur = conn.execute(
                "INSERT INTO events(title, subtitle, text, prize_coins, prize_item, "
                "prize_qty, active, created, updated) VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    payload.title.strip(), payload.subtitle.strip(), payload.text,
                    payload.prizeCoins, payload.prizeItem.strip(), payload.prizeQty,
                    int(payload.active), ts, ts,
                ),
            )
            event_id = int(cur.lastrowid)
    return {"success": True, "id": event_id}


@router.delete("/events/{event_id}")
def admin_events_delete(event_id: int, _: None = Depends(require_admin)):
    with store.connect() as conn:
        row = conn.execute("SELECT image FROM events WHERE id = ?", (event_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Ивент не найден.")
        conn.execute("DELETE FROM event_joins WHERE event_id = ?", (event_id,))
        conn.execute("DELETE FROM events WHERE id = ?", (event_id,))
    old = _event_image_file(event_id, row["image"] or "")
    if old:
        try:
            os.remove(old)
        except OSError:
            pass
    return {"success": True}


@router.post("/events/{event_id}/image")
def admin_events_image(event_id: int, payload: EventImageRequest, _: None = Depends(require_admin)):
    raw, ext = _decode_event_image(payload.data)
    with store.connect() as conn:
        row = conn.execute("SELECT image FROM events WHERE id = ?", (event_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Ивент не найден.")
        os.makedirs(EVENTS_DIR, exist_ok=True)
        name = f"event-{event_id}.{ext}"
        with open(os.path.join(EVENTS_DIR, name), "wb") as fh:
            fh.write(raw)
        conn.execute(
            "UPDATE events SET image = ?, updated = ? WHERE id = ?", (name, store.now(), event_id)
        )
    old = _event_image_file(event_id, row["image"] or "")
    if old and os.path.basename(old) != name:
        try:
            os.remove(old)
        except OSError:
            pass
    return {"success": True, "imageUrl": f"{PUBLIC_API_BASE}/events/{event_id}/image"}


@router.get("/events/{event_id}/participants")
def admin_event_participants(event_id: int, _: None = Depends(require_admin)):
    with store.connect() as conn:
        rows = conn.execute(
            """SELECT j.* FROM event_joins j JOIN events e ON e.id = j.event_id
               WHERE j.event_id = ? ORDER BY j.created DESC LIMIT 500""",
            (event_id,),
        ).fetchall()
    return {
        "participants": [
            {
                "elyId": r["ely_id"],
                "username": r["username"],
                "joined": bool(r["joined"]),
                "granted": bool(r["granted"]),
                "coinsGiven": bool(r["coins_given"]),
                "itemGiven": bool(r["item_given"]),
                "created": r["created"],
            }
            for r in rows
        ]
    }


@router.post("/events/{event_id}/prize")
def admin_event_grant_prize(
    event_id: int, payload: EventPrizeRequest, identity: dict = Depends(require_admin)
):
    """Выдать приз участнику: монеты сразу, предмет — в очередь моста на VDS."""
    with store.connect() as conn:
        event = conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        if event is None:
            raise HTTPException(status_code=404, detail="Ивент не найден.")
        join = conn.execute(
            "SELECT * FROM event_joins WHERE event_id = ? AND ely_id = ?",
            (event_id, payload.elyId),
        ).fetchone()
        if join is None or not join["joined"]:
            raise HTTPException(status_code=404, detail="Игрок не участвует в этом ивенте.")
        if join["granted"]:
            raise HTTPException(status_code=409, detail="Приз уже выдан.")
        coins = int(event["prize_coins"])
        if coins > 0:
            try:
                store.adjust_coins(
                    conn, join["ely_id"], coins, "event",
                    f"Приз ивента «{event['title']}»", actor=identity.get("login", "admin"),
                )
            except LookupError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
        conn.execute(
            "UPDATE event_joins SET granted = 1, coins_given = ?, item_given = 0 "
            "WHERE event_id = ? AND ely_id = ?",
            (1 if coins > 0 else 0, event_id, payload.elyId),
        )
    return {
        "success": True,
        "coins": coins,
        "itemQueued": bool(event["prize_item"]),
    }


@public_router.get("/events")
def public_events(request: Request):
    """Активные ивенты для лаунчера; joined — только если есть личность запроса."""
    ident = _identity_or_none(request)
    with store.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM events WHERE active = 1 ORDER BY created DESC, id DESC LIMIT 20"
        ).fetchall()
        events = []
        for row in rows:
            participants = conn.execute(
                "SELECT COUNT(*) AS n FROM event_joins WHERE event_id = ? AND joined = 1",
                (row["id"],),
            ).fetchone()["n"]
            joined = False
            if ident is not None:
                joined = conn.execute(
                    "SELECT 1 FROM event_joins WHERE event_id = ? AND ely_id = ? AND joined = 1",
                    (row["id"], ident["elyId"]),
                ).fetchone() is not None
            events.append(_event_payload(row, participants=participants, joined=joined))
    return {"available": True, "events": events}


@public_router.get("/events/wins")
def public_event_wins(request: Request):
    """История призов игрока (выданные админом)."""
    ident = ely_auth.resolve_identity(request)
    with store.connect() as conn:
        rows = conn.execute(
            """SELECT j.event_id, j.item_given, e.title AS event_title, e.prize_coins,
                      e.prize_item, e.prize_qty
               FROM event_joins j JOIN events e ON e.id = j.event_id
               WHERE j.ely_id = ? AND j.granted = 1 ORDER BY j.created DESC LIMIT 100""",
            (ident["elyId"],),
        ).fetchall()
    return {
        "available": True,
        "wins": [
            {
                "eventId": r["event_id"],
                "title": r["event_title"],
                "coins": int(r["prize_coins"]),
                "item": r["prize_item"],
                "qty": int(r["prize_qty"]),
                "itemGiven": bool(r["item_given"]),
            }
            for r in rows
        ],
    }


@public_router.get("/events/{event_id}/image")
def public_event_image(event_id: int):
    with store.connect() as conn:
        row = conn.execute("SELECT image FROM events WHERE id = ?", (event_id,)).fetchone()
    path = _event_image_file(event_id, (row["image"] if row else "") or "")
    if not path:
        raise HTTPException(status_code=404, detail="Картинка не найдена.")
    return FileResponse(path, headers={"Cache-Control": "public, max-age=3600"})


@public_router.get("/news/{news_id}/image")
def public_news_image(news_id: int):
    with store.connect() as conn:
        row = conn.execute("SELECT image FROM news WHERE id = ?", (news_id,)).fetchone()
    path = _news_image_file(news_id, (row["image"] if row else "") or "")
    if not path:
        raise HTTPException(status_code=404, detail="Картинка не найдена.")
    return FileResponse(path, headers={"Cache-Control": "public, max-age=3600"})


@public_router.post("/events/{event_id}/join")
def public_event_join(event_id: int, request: Request):
    _allow_write(request)
    ident = ely_auth.resolve_identity(request)
    with store.connect() as conn:
        event = conn.execute("SELECT active FROM events WHERE id = ?", (event_id,)).fetchone()
        if event is None or not event["active"]:
            raise HTTPException(status_code=404, detail="Ивент не найден или уже завершён.")
        if store.get_player(conn, ident["elyId"]) is None:
            raise HTTPException(
                status_code=400,
                detail="Сначала запуститесь в лаунчере — профиль создастся автоматически.",
            )
        conn.execute(
            """INSERT INTO event_joins(event_id, ely_id, username, joined, created)
               VALUES(?,?,?,1,?)
               ON CONFLICT(event_id, ely_id) DO UPDATE SET joined = 1, username = excluded.username""",
            (event_id, ident["elyId"], ident["username"], store.now()),
        )
    return {"success": True, "joined": True}


@public_router.post("/events/{event_id}/leave")
def public_event_leave(event_id: int, request: Request):
    _allow_write(request)
    ident = ely_auth.resolve_identity(request)
    with store.connect() as conn:
        # Запись не удаляем: история выданных призов должна остаться.
        conn.execute(
            "UPDATE event_joins SET joined = 0 WHERE event_id = ? AND ely_id = ?",
            (event_id, ident["elyId"]),
        )
    return {"success": True, "joined": False}


@public_router.get("/events/pending-items")
def events_pending_items(token: str = ""):
    """Очередь предметов для моста на VDS: скрипт выполняет `give` в консоли сервера."""
    _require_bridge_token(token)
    with store.connect() as conn:
        rows = conn.execute(
            """SELECT j.event_id, j.ely_id, j.username, e.prize_item AS item, e.prize_qty AS qty
               FROM event_joins j JOIN events e ON e.id = j.event_id
               WHERE j.granted = 1 AND j.item_given = 0 AND e.prize_item != ''
               ORDER BY j.created ASC LIMIT 100"""
        ).fetchall()
    return {
        "items": [
            {
                "eventId": r["event_id"],
                "elyId": r["ely_id"],
                "username": r["username"],
                "item": r["item"],
                "qty": max(1, int(r["qty"])),
            }
            for r in rows
        ]
    }


@public_router.post("/events/items-done")
def events_items_done(payload: EventItemsDoneRequest, request: Request):
    """Мост отмечает выданные предметы (после успешного `give` в консоли)."""
    _require_bridge_token(payload.token)
    done = 0
    with store.connect() as conn:
        for item in payload.items:
            event_id = item.get("eventId")
            ely_id = str(item.get("elyId") or "")
            if not isinstance(event_id, int) or not ely_id:
                continue
            cur = conn.execute(
                "UPDATE event_joins SET item_given = 1 WHERE event_id = ? AND ely_id = ? AND granted = 1",
                (event_id, ely_id),
            )
            done += cur.rowcount
    return {"success": True, "done": done}


@router.post("/join")
def admin_join(_: None = Depends(require_admin)):
    raise HTTPException(
        status_code=501,
        detail="LAN-ретранслятор комнат в FenixCraft не реализован.",
    )


# ---------------------------------------------------------------------------
# Экономика игрока (токен Ely.by)
# ---------------------------------------------------------------------------


@economy_router.post("/register")
def economy_register(payload: RegisterRequest, request: Request):
    """Регистрация лаунчера v2: уникальный launcher-ID установки + ник игрока.

    Работает и для Ely.by (личность из JWT), и для пиратки (ник из X-Offline-Nick).
    Вызывается даже у забаненных — чтобы лаунчер узнал о бане и показал окно блокировки.
    """
    _allow_write(request)
    ident = ely_auth.resolve_identity(request)
    launcher_id = payload.launcherId.strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", launcher_id):
        raise HTTPException(
            status_code=400,
            detail="launcherId: 8–64 символа, буквы/цифры/-/_ (UUID лаунчера).",
        )
    with store.connect() as conn:
        _sweep_expired_bans(conn)
        store.sweep_expired_launcher_bans(conn)
        player = store.upsert_player(
            conn, ident["elyId"], ident["username"],
            version=payload.version, ip=_client_address(request),
            account=ident["account"], launcher_id=launcher_id,
        )
        # Установка лаунчера: id + ПК + IP + ник. Бан может висеть и на самой
        # установке (бан по id из админки), поэтому проверяем обе стороны.
        store.upsert_launcher(
            conn, launcher_id, player["ely_id"], player["username"],
            ip=_client_address(request), pc=payload.pc.strip(),
            version=payload.version,
        )
        launcher_row = conn.execute(
            "SELECT * FROM launchers WHERE launcher_id = ?", (launcher_id,)
        ).fetchone()
        player_banned = store.ban_active(player)
        launcher_banned = launcher_row is not None and store.launcher_ban_active(dict(launcher_row))
        banned = player_banned or launcher_banned
        if player_banned:
            ban_reason = player.get("ban_reason", "")
            ban_expires = int(player.get("ban_expires") or 0)
        elif launcher_row is not None:
            ban_reason = launcher_row["ban_reason"]
            ban_expires = int(launcher_row["ban_expires"] or 0)
        else:
            ban_reason, ban_expires = "", 0
        return {
            "success": True,
            "elyId": player["ely_id"],
            "username": player["username"],
            "account": player["account"],
            "launcherId": launcher_id,
            "coins": player["coins"],
            "banned": banned,
            "banReason": ban_reason,
            "banExpires": ban_expires,
            "dailyIn": _daily_ready(conn, player["ely_id"]),
        }


@economy_router.get("/me")
def economy_me(request: Request, player: dict = Depends(current_player)):
    _allow_write(request)
    with store.connect() as conn:
        ely_id = player["ely_id"]
        inventory = {
            row["item_key"]: row["qty"]
            for row in conn.execute(
                "SELECT item_key, qty FROM inventory WHERE ely_id = ? AND qty > 0", (ely_id,)
            )
        }
        transactions = [
            {"id": row["id"], "kind": row["kind"], "amount": row["amount"],
             "reason": row["reason"], "created": row["created"]}
            for row in conn.execute(
                "SELECT id, kind, amount, reason, created FROM transactions "
                "WHERE ely_id = ? ORDER BY id DESC LIMIT 10", (ely_id,)
            )
        ]
        replies = [
            {"id": row["id"], "kind": row["kind"], "reply": row["reply"], "created": row["created"]}
            for row in conn.execute(
                "SELECT id, kind, reply, created FROM feedback "
                "WHERE ely_id = ? AND reply != '' ORDER BY created DESC LIMIT 5", (ely_id,)
            )
        ]
        return {
            "elyId": ely_id,
            "username": player["username"],
            "account": player["account"],
            "launcherId": player.get("launcher_id", ""),
            "coins": player["coins"],
            "banned": store.ban_active(player),
            "banReason": player.get("ban_reason", ""),
            "banExpires": int(player.get("ban_expires") or 0),
            "roles": player["roles"],
            "dailyIn": _daily_ready(conn, ely_id),
            "dailyCoins": DAILY_COINS,
            "inventory": inventory,
            "transactions": transactions,
            "replies": replies,
            "notices": _active_notices(conn),
        }


@economy_router.post("/ping")
def economy_ping(payload: PingRequest, request: Request, player: dict = Depends(current_player)):
    _allow_write(request)
    ip = _client_address(request)
    with store.connect() as conn:
        store.upsert_player(conn, player["ely_id"], player["username"],
                            version=payload.version, ip=ip, account=player["account"])
        return {
            "ok": True,
            "coins": player["coins"],
            "banned": store.ban_active(player),
            "banReason": player.get("ban_reason", ""),
            "banExpires": int(player.get("ban_expires") or 0),
            "notices": _active_notices(conn),
        }


@economy_router.post("/daily")
def economy_daily(request: Request, player: dict = Depends(current_player)):
    _allow_write(request)
    if store.ban_active(player):
        raise HTTPException(status_code=403, detail="Аккаунт заблокирован — лаунчер недоступен.")
    with store.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        wait = _daily_ready(conn, player["ely_id"])
        if wait:
            hours, minutes = divmod(wait // 3600, 60)
            raise HTTPException(
                status_code=429,
                detail=f"Ежедневный бонус уже получен. Следующий через {hours} ч {minutes} мин.",
            )
        coins = store.adjust_coins(conn, player["ely_id"], DAILY_COINS, "daily", "Ежедневный бонус")
    return {"success": True, "coins": coins, "dailyCoins": DAILY_COINS,
            "nextIn": DAILY_COOLDOWN_SECONDS}


@economy_router.post("/promo")
def economy_promo(payload: PromoRedeemRequest, request: Request,
                  player: dict = Depends(current_player)):
    _allow_write(request)
    if store.ban_active(player):
        raise HTTPException(status_code=403, detail="Аккаунт заблокирован — лаунчер недоступен.")
    code = payload.code.strip().upper()
    ely_id = player["ely_id"]
    with store.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        promo = conn.execute("SELECT * FROM promo_codes WHERE code = ?", (code,)).fetchone()
        if promo is None or not promo["active"]:
            raise HTTPException(status_code=404, detail="Промокод не найден или отключён.")
        ts = store.now()
        if promo["expires"] and promo["expires"] < ts:
            raise HTTPException(status_code=410, detail="Срок действия промокода истёк.")
        if promo["max_uses"] and promo["uses"] >= promo["max_uses"]:
            raise HTTPException(status_code=410, detail="Лимит использований промокода исчерпан.")
        if promo["per_account"]:
            used = conn.execute(
                "SELECT 1 FROM promo_usage WHERE code = ? AND ely_id = ?", (code, ely_id)
            ).fetchone()
            if used:
                raise HTTPException(status_code=409, detail="Промокод уже использован этим аккаунтом.")
        conn.execute("INSERT INTO promo_usage(code, ely_id, created) VALUES(?,?,?)", (code, ely_id, ts))
        conn.execute("UPDATE promo_codes SET uses = uses + 1 WHERE code = ?", (code,))
        if promo["reward_kind"] == "coins":
            coins = store.adjust_coins(
                conn, ely_id, promo["reward_amount"], "promo", f"Промокод {code}",
                meta={"code": code},
            )
            item = None
        else:
            store.add_item(conn, ely_id, promo["item_key"], 1,
                           f"Промокод {code}", actor="promo")
            coins = store.get_player(conn, ely_id)["coins"]
            item = promo["item_key"]
    return {"success": True, "coins": coins, "item": item, "code": code}


@economy_router.get("/cases")
def economy_cases(request: Request, player: dict = Depends(current_player)):
    _allow_write(request)
    return {"cases": load_cases(), "coins": player["coins"]}


@economy_router.post("/cases/open")
def economy_case_open(payload: CaseOpenRequest, request: Request,
                      player: dict = Depends(current_player)):
    _allow_write(request)
    if store.ban_active(player):
        raise HTTPException(status_code=403, detail="Аккаунт заблокирован — лаунчер недоступен.")
    case = next((c for c in load_cases() if c.get("id") == payload.caseId), None)
    if case is None:
        raise HTTPException(status_code=404, detail="Кейс не найден.")
    cost = int(case.get("cost") or 0)
    prizes = case.get("prizes") or []
    if not prizes:
        raise HTTPException(status_code=503, detail="Кейс пуст — попросите администратора.")
    ely_id = player["ely_id"]
    with store.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        fresh = store.get_player(conn, ely_id)
        if fresh["coins"] < cost:
            raise HTTPException(status_code=400, detail=f"Не хватает монет: нужно {cost}.")
        if cost:
            store.adjust_coins(conn, ely_id, -cost, "case", f"Кейс «{case.get('title', case['id'])}»")
        weights = [max(1, int(p.get("weight") or 1)) for p in prizes]
        prize = random.choices(prizes, weights=weights, k=1)[0]
        if prize.get("kind") == "item":
            key = str(prize.get("itemKey") or prize.get("item_key") or "").strip()
            if key:
                store.add_item(conn, ely_id, key, 1, f"Кейс «{case.get('title', '')}»")
        else:
            amount = int(prize.get("amount") or prize.get("rewardAmount") or 0)
            if amount > 0:
                store.adjust_coins(conn, ely_id, amount, "case_prize",
                                   f"Кейс «{case.get('title', '')}»: {prize.get('label', amount)}")
        coins = store.get_player(conn, ely_id)["coins"]
    return {
        "success": True,
        "coins": coins,
        "prize": {
            "kind": prize.get("kind", "coins"),
            "amount": int(prize.get("amount") or prize.get("rewardAmount") or 0),
            "itemKey": str(prize.get("itemKey") or prize.get("item_key") or ""),
            "label": str(prize.get("label") or ""),
        },
    }


@economy_router.get("/cosmetics")
def economy_cosmetics(request: Request, player: dict = Depends(current_player)):
    """Каталог косметики для магазина лаунчера: что есть на сервере и что уже куплено."""
    _allow_write(request)
    ely_id = player["ely_id"]
    with store.connect() as conn:
        owned = {
            row["item_key"]
            for row in conn.execute(
                "SELECT item_key FROM inventory WHERE ely_id = ? AND qty > 0", (ely_id,)
            )
        }
    items = []
    for item in _cosmetics_items():
        row = _cosmetics_row(item)
        row["owned"] = row["itemKey"] in owned
        items.append(row)
    return {"items": items, "coins": player["coins"]}


@economy_router.post("/buy")
def economy_buy(payload: BuyRequest, request: Request, player: dict = Depends(current_player)):
    """Покупка предмета косметики за серверные монеты: списание + инвентарь."""
    _allow_write(request)
    if store.ban_active(player):
        raise HTTPException(status_code=403, detail="Аккаунт заблокирован — покупки недоступны.")
    item_key = payload.itemKey.strip()
    item = next((c for c in _cosmetics_items()
                 if f"{c.get('kind')}:{c.get('id')}" == item_key), None)
    if item is None:
        raise HTTPException(status_code=404, detail="Предмет не найден в каталоге.")
    price = int(item.get("price") or 0)
    ely_id = player["ely_id"]
    with store.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        fresh = store.get_player(conn, ely_id)
        owned = conn.execute(
            "SELECT 1 FROM inventory WHERE ely_id = ? AND item_key = ? AND qty > 0",
            (ely_id, item_key),
        ).fetchone()
        if owned:
            raise HTTPException(status_code=409, detail="Этот предмет уже куплен.")
        if price:
            if fresh["coins"] < price:
                raise HTTPException(
                    status_code=400,
                    detail=f"Не хватает монет: нужно {price}, у вас {fresh['coins']}.",
                )
            store.adjust_coins(conn, ely_id, -price, "buy", f"Куплено «{item.get('title', item_key)}»")
        else:
            store.add_transaction(conn, ely_id, "buy", 0,
                                  f"Получено «{item.get('title', item_key)}»", actor="shop")
        store.add_item(conn, ely_id, item_key, 1,
                       f"Куплено «{item.get('title', item_key)}»")
        coins = store.get_player(conn, ely_id)["coins"]
    return {"success": True, "coins": coins, "itemKey": item_key}


@economy_router.get("/feedback/mine")
def economy_feedback_mine(request: Request, player: dict = Depends(current_player)):
    with store.connect() as conn:
        rows = conn.execute(
            "SELECT id, kind, text, created, done, reply FROM feedback "
            "WHERE ely_id = ? ORDER BY created DESC LIMIT 20",
            (player["ely_id"],),
        ).fetchall()
    return {"feedback": [dict(row) for row in rows]}


@public_router.post("/feedback")
def public_feedback(payload: FeedbackRequest, request: Request):
    """Обращение игрока: с токеном Ely.by или ником пиратки привязывается к
    аккаунту, иначе — анонимно."""
    if not _feedback_limiter.allow(_client_address(request)):
        raise HTTPException(status_code=429, detail="Слишком много обращений. Повторите позже.")
    ely_id, username = "", payload.username.strip()
    try:
        ident = ely_auth.resolve_identity(request)
        ely_id, username = ident["elyId"], ident["username"]
    except HTTPException:
        pass
    # Launcher-ID установки (UUID из launcher_identity.json): пустой или невалидный — отбрасываем.
    launcher_id = payload.launcherId.strip()
    if not (8 <= len(launcher_id) <= 64 and all(
            c.isascii() and (c.isalnum() or c in "-_") for c in launcher_id)):
        launcher_id = ""
    with store.connect() as conn:
        # Все сообщения от одного launcher-id (или аккаунта, если id нет) ведутся
        # в одном открытом тикете, пока админ не закроет его; ticketId (ответ
        # игрока из окна) добавляется прямо в этот тикет.
        target = None
        if payload.ticketId > 0:
            target = conn.execute(
                "SELECT id, text FROM feedback WHERE id = ?", (payload.ticketId,)
            ).fetchone()
        elif launcher_id:
            target = conn.execute(
                "SELECT id, text FROM feedback WHERE launcher_id = ? AND done = 0 "
                "ORDER BY id DESC LIMIT 1", (launcher_id,),
            ).fetchone()
        elif ely_id:
            target = conn.execute(
                "SELECT id, text FROM feedback WHERE ely_id = ? AND launcher_id = '' "
                "AND done = 0 ORDER BY id DESC LIMIT 1", (ely_id,),
            ).fetchone()
        if target:
            combined = f"{target['text']}\n\n— Сообщение игрока —\n{payload.text}"
            if len(combined) > 20000:
                combined = combined[:10000] + "\n…(часть переписки пропущена)…\n" + combined[-10000:]
            if username:
                conn.execute(
                    "UPDATE feedback SET text = ?, username = ? WHERE id = ?",
                    (combined, username[:32], target["id"]),
                )
            else:
                conn.execute(
                    "UPDATE feedback SET text = ? WHERE id = ?", (combined, target["id"])
                )
        else:
            conn.execute(
                "INSERT INTO feedback(ely_id, username, launcher_id, kind, text, contact, created) "
                "VALUES(?,?,?,?,?,?,?)",
                (ely_id, username[:32], launcher_id, payload.kind, payload.text,
                 payload.contact, store.now()),
            )
    return {"success": True}