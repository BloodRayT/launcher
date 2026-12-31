"""Проверка accessToken Ely.by и личность игрока для серверной экономики.

Лаунчер входит через authserver.ely.by (протокол Yggdrasil) и получает JWT-токен
с правами `minecraft_server_session`. Ely.by публикует ключи подписи в JWKS
(см. https://authserver.ely.by/.well-known/oauth-authorization-server), поэтому
бекенд проверяет подпись токена и достаёт из него UUID и ник: выдать себя за
чужой аккаунт и подменить чужой баланс так не получится.

Пиратка (offline-режим лаунчера v2): токена нет, личность — ник из заголовка
`X-Offline-Nick`. Сервер вычисляет тот же UUID, что и лаунчер
(MD5("OfflinePlayer:<nick>") с версией 3, см. launch/process.rs в launcher_v2),
поэтому аккаунт пиратки стабилен и виден в админ-панели наравне с Ely.by.
Ограничение честное: ник пиратки можно подделать — это цена пиратского режима.

Токен никуда не сохраняется и не логируется.
"""
import hashlib
import logging
import os
import re

import jwt
from fastapi import HTTPException, Request

JWKS_URI = os.getenv(
    "ELY_JWKS_URI", "https://authserver.ely.by/.well-known/jwks.json"
)
# Ely.by может подписывать JWT разными алгоритмами RS/ES — разрешаем все асимметричные.
ALGORITHMS = ["RS256", "RS384", "RS512", "ES256", "ES384", "ES512", "EdDSA"]
log = logging.getLogger("fenix.ely")

_jwk_client: jwt.PyJWKClient | None = None


def _client() -> jwt.PyJWKClient:
    global _jwk_client
    if _jwk_client is None:
        _jwk_client = jwt.PyJWKClient(JWKS_URI, cache_jwk_set=True, lifespan=3600)
    return _jwk_client


def token_from_request(request: Request) -> str:
    """Bearer-заголовок или запасной X-Ely-Token (лаунчер может слать оба)."""
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return request.headers.get("x-ely-token", "").strip()


def _pick(claims: dict, *names: str) -> str:
    for name in names:
        value = claims.get(name)
        if isinstance(value, (str, int)) and str(value).strip():
            return str(value).strip()
    return ""


def verify(token: str) -> dict:
    """Проверить JWT Ely.by и вернуть claims. Бросает HTTPException 401."""
    if not token:
        raise HTTPException(status_code=401, detail="Нужен токен Ely.by — войдите в лаунчер.")
    try:
        signing_key = _client().get_signing_key_from_jwt(token)
        claims = jwt.decode(
            token,
            signing_key.key,
            algorithms=ALGORITHMS,
            options={"verify_aud": False, "verify_iss": False, "verify_exp": True},
        )
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Сессия Ely.by истекла — войдите заново.")
    except Exception as exc:  # noqa: BLE001 — любая ошибка проверки = отказ
        log.info("JWT Ely.by не принят: %s: %s", type(exc).__name__, exc)
        raise HTTPException(status_code=401, detail="Токен Ely.by не принят сервером.")
    if not isinstance(claims, dict):
        raise HTTPException(status_code=401, detail="Некорректный токен Ely.by.")
    return claims


def identity(token: str, nick_hint: str = "") -> dict:
    """Личность игрока по токену: {"elyId", "username"}.

    Точные имена полей в JWT Ely.by могут отличаться — перебираем типовые
    варианты; идентификатор обязателен, ник подставляется из UUID.
    `nick_hint` — ник из заголовка X-Player-Nick: лаунчер знает настоящий ник
    из профиля Ely.by и присылает его, когда в JWT поля нет (иначе получился
    бы фолбэк «Игрок…»). Значение проверяется по NICK_RE — мусор не принимаем.
    """
    claims = verify(token)
    ely_id = _pick(claims, "sub", "uuid", "ely_id", "account_id", "user_id", "id", "userId")
    username = _pick(
        claims, "preferred_username", "username", "user_name", "name", "account_name", "nickname"
    )
    if not ely_id:
        log.warning("В JWT Ely.by нет идентификатора; поля: %s", sorted(claims.keys()))
        raise HTTPException(
            status_code=401,
            detail="Токен Ely.by не содержит аккаунт — обновите лаунчер до версии с серверной экономикой.",
        )
    if not username:
        if nick_hint and NICK_RE.fullmatch(nick_hint):
            username = nick_hint
        else:
            username = f"Игрок{ely_id[:8]}"
    return {"elyId": ely_id[:64], "username": username[:32], "account": "ely"}


NICK_RE = re.compile(r"^[A-Za-z0-9_]{3,16}$")


def offline_uuid(nick: str) -> str:
    """UUID пиратского аккаунта — точная копия offline_uuid() из launcher_v2.

    MD5("OfflinePlayer:<nick>"), байты 6 и 8 приводятся к виду UUID v3
    (версия 3, RFC 4122-вариант). Ник — как ввёл игрок в лаунчере.
    """
    digest = hashlib.md5(f"OfflinePlayer:{nick}".encode("utf-8")).digest()
    byte_array = bytearray(digest)
    byte_array[6] = (byte_array[6] & 0x0F) | 0x30
    byte_array[8] = (byte_array[8] & 0x3F) | 0x80
    hex_str = byte_array.hex()
    return (
        f"{hex_str[0:8]}-{hex_str[8:12]}-{hex_str[12:16]}-"
        f"{hex_str[16:20]}-{hex_str[20:32]}"
    )


def offline_identity(nick: str) -> dict:
    """Личность пиратки по нику из заголовка X-Offline-Nick."""
    nick = nick.strip()
    if not NICK_RE.fullmatch(nick):
        raise HTTPException(
            status_code=400,
            detail="Ник пиратского аккаунта: 3–16 символов, буквы/цифры/_ "
                   "(как в Minecraft-нике).",
        )
    return {"elyId": offline_uuid(nick), "username": nick, "account": "offline"}


def resolve_identity(request: Request) -> dict:
    """Личность запроса: сначала Ely.by JWT, иначе пиратка по нику.

    Порядок важен: если пришёл и токен, и ник — верим токену (он проверяемый).
    """
    token = token_from_request(request)
    if token:
        return identity(token, request.headers.get("x-player-nick", "").strip())
    nick = request.headers.get("x-offline-nick", "").strip()
    if nick:
        return offline_identity(nick)
    raise HTTPException(
        status_code=401,
        detail="Нужен вход: токен Ely.by (Authorization: Bearer …) или ник "
               "пиратки (X-Offline-Nick).",
    )