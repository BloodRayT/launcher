"""Социалка FenixCraft: друзья, кланы, чат.

Личность та же, что у экономики: JWT Ely.by (`Authorization: Bearer …`) или
ник пиратки (`X-Offline-Nick`). Тег клана становится префиксом в чате, на
табличке сервера и в лаунчере. Мост игровых префиксов (скрипт на VDS, который
синхронизирует LuckPerms) использует тот же токен, что и мост призов —
EVENTS_BRIDGE_TOKEN.
"""
import hmac
import os
import re
import threading
import time

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

import ely_auth
import security
import store

router = APIRouter(prefix="/api/launcher/social")

EVENTS_BRIDGE_TOKEN = os.getenv("EVENTS_BRIDGE_TOKEN", "")

# Записные эндпоинты: не больше 120 запросов в минуту с адреса (как экономика).
_write_limiter = security.RateLimiter(120, 60.0)
# Чат: не чаще одного сообщения в 2 секунды на игрока.
CHAT_MIN_INTERVAL = 2.0
_chat_last: dict = {}
_chat_lock = threading.Lock()

TAG_RE = re.compile(r"^[A-Za-z0-9]{2,6}$")
NICK_RE = re.compile(r"^[A-Za-z0-9_]{3,16}$")


def _allow_write(request: Request) -> None:
    if not _write_limiter.allow(security.client_address(request)):
        raise HTTPException(status_code=429, detail="Слишком много запросов. Повторите позже.")


def _ident(request: Request) -> dict:
    return ely_auth.resolve_identity(request)


def _require_player(conn, ely_id: str) -> dict:
    player = store.get_player(conn, ely_id)
    if player is None:
        raise HTTPException(
            status_code=400,
            detail="Сначала запуститесь в лаунчере — профиль создастся автоматически.",
        )
    return player


class NameRequest(BaseModel):
    name: str = Field(min_length=3, max_length=16)


class ElyRequest(BaseModel):
    elyId: str = Field(min_length=8, max_length=64)


class ClanCreateRequest(BaseModel):
    name: str = Field(min_length=3, max_length=32)
    tag: str = Field(min_length=2, max_length=6)


class ClanRankRequest(BaseModel):
    elyId: str = Field(min_length=8, max_length=64)
    rank: int = Field(ge=0, le=1)


class ChatPostRequest(BaseModel):
    room: str = Field(pattern=r"^(all|clan)$")
    text: str = Field(min_length=1, max_length=300)


# --- Друзья ---


@router.get("/friends")
def friends_list(request: Request):
    ident = _ident(request)
    with store.connect() as conn:
        friends = conn.execute(
            """SELECT f.friend_id, f.created, p.username, p.last_seen
               FROM friends f LEFT JOIN players p ON p.ely_id = f.friend_id
               WHERE f.ely_id = ? AND f.status = 'accepted'
               ORDER BY f.created DESC""",
            (ident["elyId"],),
        ).fetchall()
        incoming = conn.execute(
            """SELECT f.ely_id, f.created, p.username
               FROM friends f LEFT JOIN players p ON p.ely_id = f.ely_id
               WHERE f.friend_id = ? AND f.status = 'pending'
               ORDER BY f.created DESC""",
            (ident["elyId"],),
        ).fetchall()
        outgoing = conn.execute(
            "SELECT friend_id, created FROM friends WHERE ely_id = ? AND status = 'pending'",
            (ident["elyId"],),
        ).fetchall()
        blocked = conn.execute(
            """SELECT b.blocked_id, b.created, p.username
               FROM blocks b LEFT JOIN players p ON p.ely_id = b.blocked_id
               WHERE b.ely_id = ? ORDER BY b.created DESC""",
            (ident["elyId"],),
        ).fetchall()
    return {
        "friends": [
            {
                "elyId": r["friend_id"],
                "username": r["username"] or f"Игрок{r['friend_id'][:8]}",
                "addedAt": r["created"],
                "lastSeen": int(r["last_seen"] or 0),
            }
            for r in friends
        ],
        "incoming": [
            {
                "elyId": r["ely_id"],
                "username": r["username"] or f"Игрок{r['ely_id'][:8]}",
                "created": r["created"],
            }
            for r in incoming
        ],
        "outgoing": [{"elyId": r["friend_id"], "created": r["created"]} for r in outgoing],
        "blocked": [
            {"elyId": r["blocked_id"], "username": r["username"] or "", "created": r["created"]}
            for r in blocked
        ],
    }


def _find_target(conn, ident: dict, raw_name: str) -> dict:
    """Игрок по нику для заявки/блока: не я, не заблокирован, профиль есть."""
    name = raw_name.strip()
    if not NICK_RE.fullmatch(name):
        raise HTTPException(status_code=400, detail="Ник: 3–16 символов, буквы/цифры/_.")
    target = store.player_by_name(conn, name)
    if target is None:
        raise HTTPException(
            status_code=404,
            detail="Игрок не найден — пусть сначала запустит лаунчер.",
        )
    if target["ely_id"] == ident["elyId"]:
        raise HTTPException(status_code=400, detail="Нельзя добавить самого себя.")
    return target


@router.post("/friends/request")
def friends_request(payload: NameRequest, request: Request):
    _allow_write(request)
    ident = _ident(request)
    with store.connect() as conn:
        target = _find_target(conn, ident, payload.name)
        tid = target["ely_id"]
        me = conn.execute(
            "SELECT status FROM friends WHERE (ely_id = ? AND friend_id = ?) OR (ely_id = ? AND friend_id = ?)",
            (ident["elyId"], tid, tid, ident["elyId"]),
        ).fetchone()
        if me is not None:
            raise HTTPException(status_code=400, detail="Заявка уже отправлена или вы уже друзья.")
        if conn.execute(
            "SELECT 1 FROM blocks WHERE (ely_id = ? AND blocked_id = ?) OR (ely_id = ? AND blocked_id = ?)",
            (ident["elyId"], tid, tid, ident["elyId"]),
        ).fetchone():
            raise HTTPException(status_code=400, detail="Игрок в блокировке — снимите блок сначала.")
        conn.execute(
            "INSERT INTO friends(ely_id, friend_id, status, created) VALUES(?, ?, 'pending', ?)",
            (ident["elyId"], tid, store.now()),
        )
    return {"success": True, "requested": payload.name.strip()}


@router.post("/friends/accept")
def friends_accept(payload: ElyRequest, request: Request):
    _allow_write(request)
    ident = _ident(request)
    ts = store.now()
    with store.connect() as conn:
        row = conn.execute(
            "SELECT 1 FROM friends WHERE ely_id = ? AND friend_id = ? AND status = 'pending'",
            (payload.elyId, ident["elyId"]),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Заявка не найдена.")
        conn.execute(
            "UPDATE friends SET status = 'accepted' WHERE ely_id = ? AND friend_id = ?",
            (payload.elyId, ident["elyId"]),
        )
        conn.execute(
            """INSERT INTO friends(ely_id, friend_id, status, created) VALUES(?, ?, 'accepted', ?)
               ON CONFLICT(ely_id, friend_id) DO UPDATE SET status = 'accepted'""",
            (ident["elyId"], payload.elyId, ts),
        )
    return {"success": True}


@router.post("/friends/decline")
def friends_decline(payload: ElyRequest, request: Request):
    _allow_write(request)
    ident = _ident(request)
    with store.connect() as conn:
        conn.execute(
            "DELETE FROM friends WHERE ely_id = ? AND friend_id = ? AND status = 'pending'",
            (payload.elyId, ident["elyId"]),
        )
    return {"success": True}


@router.delete("/friends/{ely_id}")
def friends_remove(ely_id: str, request: Request):
    _allow_write(request)
    ident = _ident(request)
    with store.connect() as conn:
        conn.execute(
            "DELETE FROM friends WHERE (ely_id = ? AND friend_id = ?) OR (ely_id = ? AND friend_id = ?)",
            (ident["elyId"], ely_id, ely_id, ident["elyId"]),
        )
    return {"success": True}


@router.post("/blocks")
def blocks_add(payload: NameRequest, request: Request):
    _allow_write(request)
    ident = _ident(request)
    with store.connect() as conn:
        target = _find_target(conn, ident, payload.name)
        tid = target["ely_id"]
        conn.execute(
            """INSERT INTO blocks(ely_id, blocked_id, created) VALUES(?, ?, ?)
               ON CONFLICT(ely_id, blocked_id) DO NOTHING""",
            (ident["elyId"], tid, store.now()),
        )
        # Друзья с заблокированным больше не могут писать в чат и звать в клан.
        conn.execute(
            "DELETE FROM friends WHERE (ely_id = ? AND friend_id = ?) OR (ely_id = ? AND friend_id = ?)",
            (ident["elyId"], tid, tid, ident["elyId"]),
        )
        conn.execute(
            "DELETE FROM clan_invites WHERE (ely_id = ? AND clan_id IN (SELECT clan_id FROM clan_members WHERE ely_id = ?))",
            (tid, ident["elyId"]),
        )
    return {"success": True}


@router.delete("/blocks/{ely_id}")
def blocks_remove(ely_id: str, request: Request):
    _allow_write(request)
    ident = _ident(request)
    with store.connect() as conn:
        conn.execute(
            "DELETE FROM blocks WHERE ely_id = ? AND blocked_id = ?",
            (ident["elyId"], ely_id),
        )
    return {"success": True}


# --- Кланы ---


def _my_clan(conn, ely_id: str) -> dict | None:
    row = conn.execute(
        """SELECT c.id, c.name, c.tag, c.leader_id, c.created, m.rank
           FROM clan_members m JOIN clans c ON c.id = m.clan_id
           WHERE m.ely_id = ?""",
        (ely_id,),
    ).fetchone()
    return dict(row) if row else None


def _clan_is_officer(clan: dict, ely_id: str) -> bool:
    return clan["leader_id"] == ely_id or int(clan["rank"]) >= 1


def _clan_payload(clan: dict, members: int) -> dict:
    return {
        "id": clan["id"],
        "name": clan["name"],
        "tag": clan["tag"],
        "leaderId": clan["leader_id"],
        "members": members,
        "created": clan["created"],
    }


def _identity_optional(request: Request) -> dict | None:
    """Личность без ошибки: None для анонима (публичные списки кланов)."""
    try:
        return ely_auth.resolve_identity(request)
    except HTTPException:
        return None


@router.get("/clans")
def clans_list(request: Request):
    ident = _identity_optional(request)
    with store.connect() as conn:
        rows = conn.execute(
            """SELECT c.id, c.name, c.tag, c.leader_id, c.created,
                      (SELECT COUNT(*) FROM clan_members m WHERE m.clan_id = c.id) AS members
               FROM clans c ORDER BY members DESC, c.created ASC LIMIT 100"""
        ).fetchall()
        my_ids = set()
        if ident is not None:
            mine = conn.execute("SELECT clan_id FROM clan_members WHERE ely_id = ?", (ident["elyId"],)).fetchall()
            my_ids = {r["clan_id"] for r in mine}
    return {
        "clans": [
            {
                "id": r["id"],
                "name": r["name"],
                "tag": r["tag"],
                "leaderId": r["leader_id"],
                "members": r["members"],
                "joined": r["id"] in my_ids,
            }
            for r in rows
        ]
    }


@router.get("/clans/mine")
def clans_mine(request: Request):
    ident = _ident(request)
    with store.connect() as conn:
        clan = _my_clan(conn, ident["elyId"])
        # Приглашения показываем и без клана — иначе их некуда принять.
        invites = conn.execute(
            """SELECT i.ely_id, i.created, c.name AS clan_name, c.tag AS clan_tag
               FROM clan_invites i JOIN clans c ON c.id = i.clan_id
               WHERE i.ely_id = ?""",
            (ident["elyId"],),
        ).fetchall()
        if clan is None:
            return {"clan": None, "members": [], "invites": _invites_payload(invites)}
        members = conn.execute(
            """SELECT m.ely_id, m.username, m.rank, m.joined, p.last_seen
               FROM clan_members m LEFT JOIN players p ON p.ely_id = m.ely_id
               WHERE m.clan_id = ? ORDER BY m.rank DESC, m.joined ASC""",
            (clan["id"],),
        ).fetchall()
    return {
        "clan": {**_clan_payload(clan, len(members)), "rank": clan["rank"],
                 "isLeader": clan["leader_id"] == ident["elyId"]},
        "members": [
            {
                "elyId": r["ely_id"],
                "username": r["username"] or f"Игрок{r['ely_id'][:8]}",
                "rank": r["rank"],
                "isLeader": r["ely_id"] == clan["leader_id"],
                "joined": r["joined"],
                "lastSeen": int(r["last_seen"] or 0),
            }
            for r in members
        ],
        "invites": _invites_payload(invites),
    }


def _invites_payload(rows) -> list:
    return [
        {"elyId": r["ely_id"], "clanName": r["clan_name"], "clanTag": r["clan_tag"], "created": r["created"]}
        for r in rows
    ]


@router.post("/clans/create")
def clans_create(payload: ClanCreateRequest, request: Request):
    _allow_write(request)
    ident = _ident(request)
    name = payload.name.strip()
    tag = payload.tag.strip().upper()
    if len(name) < 3:
        raise HTTPException(status_code=400, detail="Название клана — от 3 символов.")
    if not TAG_RE.fullmatch(tag):
        raise HTTPException(status_code=400, detail="Тег: 2–6 символов, только латиница и цифры.")
    with store.connect() as conn:
        _require_player(conn, ident["elyId"])
        if _my_clan(conn, ident["elyId"]) is not None:
            raise HTTPException(status_code=400, detail="Вы уже в клане — сначала выйдите.")
        exists = conn.execute(
            "SELECT 1 FROM clans WHERE name = ? COLLATE NOCASE OR tag = ? COLLATE NOCASE",
            (name, tag),
        ).fetchone()
        if exists is not None:
            raise HTTPException(status_code=400, detail="Название или тег уже заняты.")
        ts = store.now()
        cur = conn.execute(
            "INSERT INTO clans(name, tag, leader_id, created) VALUES(?, ?, ?, ?)",
            (name, tag, ident["elyId"], ts),
        )
        clan_id = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO clan_members(clan_id, ely_id, username, rank, joined) VALUES(?, ?, ?, 1, ?)",
            (clan_id, ident["elyId"], ident["username"], ts),
        )
    return {"success": True, "id": clan_id}


@router.post("/clans/invite")
def clans_invite(payload: NameRequest, request: Request):
    _allow_write(request)
    ident = _ident(request)
    with store.connect() as conn:
        clan = _my_clan(conn, ident["elyId"])
        if clan is None:
            raise HTTPException(status_code=400, detail="Вы не в клане.")
        if not _clan_is_officer(clan, ident["elyId"]):
            raise HTTPException(status_code=403, detail="Приглашать могут только глава и кураторы.")
        target = _find_target(conn, ident, payload.name)
        tid = target["ely_id"]
        if conn.execute(
            "SELECT 1 FROM clan_members WHERE ely_id = ?", (tid,)
        ).fetchone():
            raise HTTPException(status_code=400, detail="Игрок уже состоит в клане.")
        if conn.execute(
            "SELECT 1 FROM blocks WHERE (ely_id = ? AND blocked_id = ?) OR (ely_id = ? AND blocked_id = ?)",
            (tid, ident["elyId"], ident["elyId"], tid),
        ).fetchone():
            raise HTTPException(status_code=400, detail="Между игроками блокировка.")
        conn.execute(
            """INSERT INTO clan_invites(clan_id, ely_id, created) VALUES(?, ?, ?)
               ON CONFLICT(clan_id, ely_id) DO NOTHING""",
            (clan["id"], tid, store.now()),
        )
    return {"success": True, "invited": payload.name.strip()}


@router.post("/clans/accept")
def clans_accept(request: Request):
    _allow_write(request)
    ident = _ident(request)
    with store.connect() as conn:
        invite = conn.execute(
            "SELECT clan_id FROM clan_invites WHERE ely_id = ? ORDER BY created DESC LIMIT 1",
            (ident["elyId"],),
        ).fetchone()
        if invite is None:
            raise HTTPException(status_code=404, detail="Приглашение не найдено.")
        if _my_clan(conn, ident["elyId"]) is not None:
            conn.execute("DELETE FROM clan_invites WHERE ely_id = ?", (ident["elyId"],))
            raise HTTPException(status_code=400, detail="Вы уже в клане.")
        conn.execute(
            """INSERT INTO clan_members(clan_id, ely_id, username, rank, joined) VALUES(?, ?, ?, 0, ?)
               ON CONFLICT(clan_id, ely_id) DO NOTHING""",
            (invite["clan_id"], ident["elyId"], ident["username"], store.now()),
        )
        conn.execute("DELETE FROM clan_invites WHERE ely_id = ?", (ident["elyId"],))
    return {"success": True}


@router.post("/clans/decline")
def clans_decline(request: Request):
    """Приглашённый отклоняет все приглашения к себе."""
    _allow_write(request)
    ident = _ident(request)
    with store.connect() as conn:
        conn.execute("DELETE FROM clan_invites WHERE ely_id = ?", (ident["elyId"],))
    return {"success": True}


@router.post("/clans/leave")
def clans_leave(request: Request):
    _allow_write(request)
    ident = _ident(request)
    with store.connect() as conn:
        clan = _my_clan(conn, ident["elyId"])
        if clan is None:
            raise HTTPException(status_code=400, detail="Вы не в клане.")
        conn.execute("DELETE FROM clan_members WHERE clan_id = ? AND ely_id = ?", (clan["id"], ident["elyId"]))
        if clan["leader_id"] == ident["elyId"]:
            heir = conn.execute(
                """SELECT ely_id, username FROM clan_members WHERE clan_id = ?
                   ORDER BY joined ASC, ely_id ASC LIMIT 1""",
                (clan["id"],),
            ).fetchone()
            if heir is None:
                # Последний выходец — клан распускается.
                conn.execute("DELETE FROM clans WHERE id = ?", (clan["id"],))
                conn.execute("DELETE FROM clan_members WHERE clan_id = ?", (clan["id"],))
                conn.execute("DELETE FROM clan_invites WHERE clan_id = ?", (clan["id"],))
            else:
                conn.execute("UPDATE clans SET leader_id = ? WHERE id = ?", (heir["ely_id"], clan["id"]))
                conn.execute(
                    "UPDATE clan_members SET rank = 1 WHERE clan_id = ? AND ely_id = ?",
                    (clan["id"], heir["ely_id"]),
                )
    return {"success": True}


@router.post("/clans/kick")
def clans_kick(payload: ElyRequest, request: Request):
    _allow_write(request)
    ident = _ident(request)
    with store.connect() as conn:
        clan = _my_clan(conn, ident["elyId"])
        if clan is None:
            raise HTTPException(status_code=400, detail="Вы не в клане.")
        if not _clan_is_officer(clan, ident["elyId"]):
            raise HTTPException(status_code=403, detail="Кикать могут только глава и кураторы.")
        if payload.elyId == clan["leader_id"]:
            raise HTTPException(status_code=400, detail="Главу клана исключить нельзя — только распустить.")
        target = conn.execute(
            "SELECT rank FROM clan_members WHERE clan_id = ? AND ely_id = ?",
            (clan["id"], payload.elyId),
        ).fetchone()
        if target is None:
            raise HTTPException(status_code=404, detail="Игрок не в клане.")
        if int(target["rank"]) >= 1 and clan["leader_id"] != ident["elyId"]:
            raise HTTPException(status_code=403, detail="Кикать кураторов может только глава.")
        conn.execute(
            "DELETE FROM clan_members WHERE clan_id = ? AND ely_id = ?",
            (clan["id"], payload.elyId),
        )
        conn.execute("DELETE FROM clan_invites WHERE ely_id = ?", (payload.elyId,))
    return {"success": True}


@router.post("/clans/rank")
def clans_rank(payload: ClanRankRequest, request: Request):
    _allow_write(request)
    ident = _ident(request)
    with store.connect() as conn:
        clan = _my_clan(conn, ident["elyId"])
        if clan is None or clan["leader_id"] != ident["elyId"]:
            raise HTTPException(status_code=403, detail="Звания назначает только глава клана.")
        if payload.elyId == clan["leader_id"]:
            raise HTTPException(status_code=400, detail="Звание главы изменить нельзя.")
        target = conn.execute(
            "SELECT 1 FROM clan_members WHERE clan_id = ? AND ely_id = ?",
            (clan["id"], payload.elyId),
        ).fetchone()
        if target is None:
            raise HTTPException(status_code=404, detail="Игрок не в клане.")
        conn.execute(
            "UPDATE clan_members SET rank = ? WHERE clan_id = ? AND ely_id = ?",
            (payload.rank, clan["id"], payload.elyId),
        )
    return {"success": True, "rank": payload.rank}


# --- Чат ---


def _chat_payload(row, my_id: str) -> dict:
    return {
        "id": row["id"],
        "me": row["ely_id"] == my_id,
        "username": row["username"],
        "tag": row["tag"],
        "text": row["text"],
        "created": row["created"],
    }


@router.get("/chat")
def chat_get(request: Request, room: str = "all", after: int = 0):
    ident = _ident(request)
    if room not in ("all", "clan"):
        raise HTTPException(status_code=400, detail="Комната: all или clan.")
    with store.connect() as conn:
        clan_id = 0
        if room == "clan":
            clan = _my_clan(conn, ident["elyId"])
            if clan is None:
                return {"messages": []}
            clan_id = clan["id"]
        rows = conn.execute(
            """SELECT id, ely_id, username, tag, text, created
               FROM chat_messages
               WHERE room = ? AND clan_id = ? AND id > ?
               ORDER BY id ASC LIMIT 100""",
            (room, clan_id, max(0, after)),
        ).fetchall()
        # Заблокированные собеседники не показываются.
        blocked = {
            r["blocked_id"]
            for r in conn.execute("SELECT blocked_id FROM blocks WHERE ely_id = ?", (ident["elyId"],))
        }
    return {
        "messages": [
            _chat_payload(r, ident["elyId"]) for r in rows if r["ely_id"] not in blocked
        ]
    }


@router.post("/chat")
def chat_post(payload: ChatPostRequest, request: Request):
    _allow_write(request)
    ident = _ident(request)
    text = payload.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="Пустое сообщение.")
    with store.connect() as conn:
        clan_id = 0
        tag = ""
        if payload.room == "clan":
            clan = _my_clan(conn, ident["elyId"])
            if clan is None:
                raise HTTPException(status_code=400, detail="Клановый чат — только для клана.")
            clan_id = clan["id"]
            tag = clan["tag"]
        # Антифлуд: не чаще одного сообщения в CHAT_MIN_INTERVAL на игрока.
        # Отклонённые сообщения (пустое, чужой клан) слот не тратят.
        with _chat_lock:
            last = _chat_last.get(ident["elyId"], 0.0)
            wait = last + CHAT_MIN_INTERVAL - time.time()
            if wait > 0:
                raise HTTPException(status_code=429, detail=f"Пишите реже — через {wait:.0f} с.")
            _chat_last[ident["elyId"]] = time.time()
        # Имя игрока актуализируется при отправке.
        conn.execute(
            "UPDATE players SET username = ? WHERE ely_id = ?", (ident["username"], ident["elyId"])
        )
        cur = conn.execute(
            """INSERT INTO chat_messages(room, clan_id, ely_id, username, tag, text, created)
               VALUES(?, ?, ?, ?, ?, ?, ?)""",
            (payload.room, clan_id, ident["elyId"], ident["username"], tag, text[:300], store.now()),
        )
        row = conn.execute(
            "SELECT id, ely_id, username, tag, text, created FROM chat_messages WHERE id = ?",
            (int(cur.lastrowid),),
        ).fetchone()
    return {"success": True, "message": _chat_payload(row, ident["elyId"])}


# --- Мост игровых префиксов (LuckPerms на VDS) ---


@router.get("/bridge/clan-prefixes")
def bridge_clan_prefixes(token: str = ""):
    """Состав кланов для скрипта-моста: какой префикс выставить какому нику."""
    if not EVENTS_BRIDGE_TOKEN:
        raise HTTPException(status_code=503, detail="Мост на сервере не настроен.")
    if not hmac.compare_digest(token, EVENTS_BRIDGE_TOKEN):
        raise HTTPException(status_code=403, detail="Неверный токен моста.")
    with store.connect() as conn:
        # Берём актуальный ник из players — игрок мог сменить имя после вступления.
        rows = conn.execute(
            """SELECT COALESCE(NULLIF(p.username, ''), m.username) AS username, c.tag
               FROM clan_members m
               JOIN clans c ON c.id = m.clan_id
               LEFT JOIN players p ON p.ely_id = m.ely_id
               WHERE COALESCE(NULLIF(p.username, ''), m.username) != ''
               ORDER BY c.tag, username"""
        ).fetchall()
    return {"players": [{"username": r["username"], "tag": r["tag"]} for r in rows]}