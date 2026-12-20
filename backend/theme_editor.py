"""Доступ администратора к редактору тем и публикация тем в GitHub.

Пароль хранится в отдельном текстовом файле на сервере (THEME_EDITOR_PASSWORD_FILE).
Файл можно менять вручную: изменения подхватываются при следующем входе, а старые
сессии перестают действовать, потому что токен подписан текущим паролем.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import threading
import time
from collections import deque

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

BASE_DIR = os.path.dirname(__file__)
PASSWORD_FILE = os.getenv("THEME_EDITOR_PASSWORD_FILE", os.path.join(BASE_DIR, "theme_editor_password.txt"))
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")
GITHUB_REPO = os.getenv("GITHUB_REPO", "BloodRayT/launcher")
GITHUB_BRANCH = os.getenv("GITHUB_BRANCH", "main")
# Темы, выгруженные из редактора: лаунчер игрока скачивает их при запуске.
# Каталог лежит на записываемом томе data, поэтому переживает пересборку контейнера.
THEMES_DIR = os.path.join(BASE_DIR, "data", "themes")
# Темы для вшивания в сборку через published-themes/ (резервная выгрузка на GitHub).
GITHUB_THEMES_DIR = "published-themes"

THEME_ID = re.compile(r"^[a-z0-9][a-z0-9-]{1,47}$")
# Оригинальная изумрудная тема никогда не переделывается и не переопределяется.
EDITABLE_BASES = ("neonset", "copper", "lava", "amber")
TOKEN_TTL_SECONDS = 12 * 3600
MAX_THEMES = 100
MAX_THEME_BYTES = 9 * 1024 * 1024
MAX_TOTAL_BYTES = 32 * 1024 * 1024
LOGIN_LIMIT = 8
LOGIN_WINDOW_SECONDS = 300
MAX_ADDRESS_LENGTH = 64

router = APIRouter(prefix="/api/launcher/admin")
# Публичная часть: список тем и скачивание файла. Ничего секретного здесь нет.
public_router = APIRouter(prefix="/api/launcher")
_attempts: dict = {}
_attempts_lock = threading.Lock()


class LoginRequest(BaseModel):
    password: str = Field(max_length=256)


class PublishRequest(BaseModel):
    token: str = Field(max_length=512)
    themes: list[dict] = Field(default_factory=list, max_length=MAX_THEMES)


class SaveThemesRequest(BaseModel):
    token: str = Field(max_length=512)
    themes: list[dict] = Field(default_factory=list, max_length=MAX_THEMES)


class DeleteThemeRequest(BaseModel):
    token: str = Field(max_length=512)
    id: str = Field(max_length=48)


def _client_address(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    address = forwarded.rsplit(",", 1)[-1].strip()[:MAX_ADDRESS_LENGTH]
    return address or (request.client.host if request.client else "unknown")


def _allow_login(address: str) -> bool:
    now = time.monotonic()
    with _attempts_lock:
        recent = _attempts.setdefault(address, deque())
        while recent and now - recent[0] > LOGIN_WINDOW_SECONDS:
            recent.popleft()
        if len(recent) >= LOGIN_LIMIT:
            return False
        recent.append(now)
        if len(_attempts) > 10000:
            _attempts.clear()
    return True


def _read_password() -> str:
    """Первый непустой некомментарный ряд файла. Пустой файл = вход запрещён."""
    try:
        with open(PASSWORD_FILE, "r", encoding="utf-8") as f:
            for line in f:
                value = line.strip()
                if value and not value.startswith("#"):
                    return value
    except OSError:
        return ""
    return ""


def _sign(password: str, expires: int) -> str:
    message = f"theme-editor:{expires}".encode("ascii")
    return hmac.new(password.encode("utf-8"), message, hashlib.sha256).hexdigest()


def _make_token(password: str) -> tuple:
    expires = int(time.time()) + TOKEN_TTL_SECONDS
    return f"{expires}.{_sign(password, expires)}", expires


def _token_valid(token: str, password: str) -> bool:
    expires_raw, _, signature = token.partition(".")
    if not expires_raw.isdigit() or not signature:
        return False
    if int(expires_raw) < time.time():
        return False
    expected = _sign(password, int(expires_raw))
    return hmac.compare_digest(expected, signature)


def _theme_path(theme_id: str) -> str:
    return os.path.join(THEMES_DIR, f"{theme_id}.json")


def _read_theme(theme_id: str) -> bytes | None:
    """Сырые байты файла темы: хэш в списке считается по ним же."""
    path = _theme_path(theme_id)
    try:
        if os.path.getsize(path) > MAX_THEME_BYTES:
            return None
        with open(path, "rb") as handle:
            return handle.read(MAX_THEME_BYTES + 1)
    except OSError:
        return None


def _theme_summary(theme_id: str, data: bytes) -> dict | None:
    if len(data) > MAX_THEME_BYTES:
        return None
    try:
        theme = json.loads(data)
    except ValueError:
        return None
    if not isinstance(theme, dict) or theme.get("base") not in EDITABLE_BASES:
        return None
    name = theme.get("name")
    try:
        updated_at = int(os.path.getmtime(_theme_path(theme_id)) * 1000)
    except OSError:
        updated_at = 0
    return {
        "id": theme_id,
        "name": (name if isinstance(name, str) else "").strip()[:48] or theme_id,
        "base": theme["base"],
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "updatedAt": updated_at,
    }


def _theme_index() -> list:
    try:
        names = sorted(os.listdir(THEMES_DIR))
    except OSError:
        return []
    index = []
    for name in names:
        if not name.endswith(".json"):
            continue
        theme_id = name[:-5]
        if not THEME_ID.fullmatch(theme_id) or theme_id == "emerald":
            continue
        data = _read_theme(theme_id)
        if data is None:
            continue
        summary = _theme_summary(theme_id, data)
        if summary:
            index.append(summary)
    return index


def _write_theme(theme: dict) -> None:
    os.makedirs(THEMES_DIR, exist_ok=True)
    data = json.dumps(theme, ensure_ascii=False, indent=2).encode("utf-8")
    path = _theme_path(theme["id"])
    temporary = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    with open(temporary, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


@public_router.get("/themes")
def list_themes():
    return {"themes": _theme_index()}


@public_router.get("/themes/{theme_id}")
def get_theme(theme_id: str):
    if not THEME_ID.fullmatch(theme_id) or theme_id == "emerald":
        raise HTTPException(status_code=404, detail="Тема не найдена.")
    data = _read_theme(theme_id)
    if data is None:
        raise HTTPException(status_code=404, detail="Тема не найдена.")
    return Response(
        content=data,
        media_type="application/json",
        headers={"ETag": hashlib.sha256(data).hexdigest(), "Cache-Control": "no-cache"},
    )


@router.post("/themes")
def save_themes(request: SaveThemesRequest):
    password = _read_password()
    if not password:
        raise HTTPException(status_code=503, detail="Пароль редактора тем не задан на сервере.")
    if not _token_valid(request.token, password):
        raise HTTPException(status_code=401, detail="Сессия истекла — введите пароль заново.")
    themes = _validate_themes(request.themes)
    for theme in themes:
        _write_theme(theme)
    return {"success": True, "saved": [theme["id"] for theme in themes]}


@router.post("/themes/delete")
def delete_theme(request: DeleteThemeRequest):
    password = _read_password()
    if not password:
        raise HTTPException(status_code=503, detail="Пароль редактора тем не задан на сервере.")
    if not _token_valid(request.token, password):
        raise HTTPException(status_code=401, detail="Сессия истекла — введите пароль заново.")
    if not THEME_ID.fullmatch(request.id) or request.id == "emerald":
        raise HTTPException(status_code=400, detail="Некорректный идентификатор темы.")
    try:
        os.remove(_theme_path(request.id))
    except FileNotFoundError:
        pass
    return {"success": True, "deleted": request.id}


def _github_client(token: str) -> httpx.Client:
    return httpx.Client(
        timeout=20.0,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )


def _github_put_file(client: httpx.Client, repo: str, branch: str, path: str, content: bytes, message: str) -> None:
    url = f"https://api.github.com/repos/{repo}/contents/{path}"
    existing = client.get(url, params={"ref": branch})
    sha = None
    if existing.status_code == 200:
        sha = existing.json().get("sha")
    elif existing.status_code != 404:
        raise HTTPException(status_code=502, detail=f"GitHub не дал прочитать файл {path}: {existing.status_code}")
    payload = {
        "message": message,
        "content": base64.b64encode(content).decode("ascii"),
        "branch": branch,
    }
    if sha:
        payload["sha"] = sha
    response = client.put(url, json=payload)
    if response.status_code not in (200, 201):
        raise HTTPException(status_code=502, detail=f"GitHub отклонил публикацию {path}: {response.status_code}")


def _validate_themes(themes: list) -> list:
    if not isinstance(themes, list) or not themes:
        raise HTTPException(status_code=400, detail="Нет тем для публикации.")
    if len(themes) > MAX_THEMES:
        raise HTTPException(status_code=400, detail="Слишком много тем для публикации.")
    total = 0
    checked = []
    for theme in themes:
        if not isinstance(theme, dict):
            raise HTTPException(status_code=400, detail="Тема должна быть JSON-объектом.")
        theme_id = theme.get("id")
        if not isinstance(theme_id, str) or not THEME_ID.fullmatch(theme_id) or theme_id == "emerald":
            raise HTTPException(status_code=400, detail="Некорректный идентификатор темы.")
        if theme.get("base") not in EDITABLE_BASES:
            raise HTTPException(status_code=400, detail="Тема может переделывать только 4 темы, кроме оригинальной изумрудной.")
        size = len(json.dumps(theme, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        if size > MAX_THEME_BYTES:
            raise HTTPException(status_code=413, detail=f"Тема {theme_id} слишком большая.")
        total += size
        if total > MAX_TOTAL_BYTES:
            raise HTTPException(status_code=413, detail="Суммарный размер тем слишком большой.")
        checked.append(theme)
    return checked


@router.post("/login")
def login(payload: LoginRequest, request: Request):
    if not _allow_login(_client_address(request)):
        raise HTTPException(status_code=429, detail="Слишком много попыток входа. Повторите позже.")
    password = _read_password()
    if not password:
        raise HTTPException(status_code=503, detail="Пароль редактора тем не задан на сервере.")
    if not hmac.compare_digest(payload.password.encode("utf-8"), password.encode("utf-8")):
        raise HTTPException(status_code=401, detail="Неверный пароль.")
    token, expires = _make_token(password)
    return {"token": token, "expiresAt": expires * 1000}


@router.post("/publish")
def publish(request: PublishRequest):
    password = _read_password()
    if not password:
        raise HTTPException(status_code=503, detail="Пароль редактора тем не задан на сервере.")
    if not _token_valid(request.token, password):
        raise HTTPException(status_code=401, detail="Сессия истекла — введите пароль заново.")
    themes = _validate_themes(request.themes)
    if not GITHUB_TOKEN:
        raise HTTPException(status_code=503, detail="На сервере не настроен GITHUB_TOKEN.")
    published = []
    try:
        with _github_client(GITHUB_TOKEN) as client:
            for theme in themes:
                content = json.dumps(theme, ensure_ascii=False, indent=2).encode("utf-8")
                path = f"{GITHUB_THEMES_DIR}/{theme['id']}.json"
                message = f"Тема {theme.get('name') or theme['id']} из редактора тем"
                _github_put_file(client, GITHUB_REPO, GITHUB_BRANCH, path, content, message)
                published.append(theme["id"])
    except httpx.HTTPError:
        raise HTTPException(status_code=502, detail="Не удалось связаться с GitHub.")
    return {"success": True, "published": published, "repo": GITHUB_REPO, "branch": GITHUB_BRANCH}
