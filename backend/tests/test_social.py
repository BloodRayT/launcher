# -*- coding: utf-8 -*-
"""Тесты социалки: друзья, блокировка, кланы, чат, мост префиксов."""
import pytest
from fastapi.testclient import TestClient

import admin_panel
import app as backend
import security
import social
import store


@pytest.fixture
def db(tmp_path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(store, "DB_PATH", str(tmp_path / "admin.db"))
    admin_panel.init_db()
    return store


@pytest.fixture
def client(db, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    security.reset_rate_limit()
    monkeypatch.setattr(social, "_write_limiter", security.RateLimiter(10000, 60.0))
    monkeypatch.setattr(social, "EVENTS_BRIDGE_TOKEN", "bridge-secret")
    social._chat_last.clear()
    return TestClient(backend.app, client=("127.0.0.1", 50001))


def _register(client: TestClient, nick: str, launcher_id: str) -> dict:
    response = client.post(
        "/api/launcher/economy/register",
        json={"launcherId": launcher_id, "version": "0.14.0"},
        headers={"x-offline-nick": nick},
    )
    assert response.status_code == 200
    return response.json()


def _nick(nick: str) -> dict:
    return {"x-offline-nick": nick}


def test_friends_request_accept_remove(client: TestClient) -> None:
    alice = _register(client, "Alice", "launcher-uuid-1001")
    bob = _register(client, "Bob", "launcher-uuid-1002")

    # Заявка к несуществующему игроку — 404, к себе — 400.
    assert client.post(
        "/api/launcher/social/friends/request",
        json={"name": "Ghost"}, headers=_nick("Alice"),
    ).status_code == 404
    assert client.post(
        "/api/launcher/social/friends/request",
        json={"name": "Alice"}, headers=_nick("Alice"),
    ).status_code == 400

    sent = client.post(
        "/api/launcher/social/friends/request",
        json={"name": "Bob"}, headers=_nick("Alice"),
    )
    assert sent.status_code == 200

    # Повторная заявка отклоняется.
    assert client.post(
        "/api/launcher/social/friends/request",
        json={"name": "Bob"}, headers=_nick("Alice"),
    ).status_code == 400

    bob_friends = client.get("/api/launcher/social/friends", headers=_nick("Bob")).json()
    assert [i["username"] for i in bob_friends["incoming"]] == ["Alice"]

    alice_id = alice["elyId"]
    accepted = client.post(
        "/api/launcher/social/friends/accept",
        json={"elyId": alice_id}, headers=_nick("Bob"),
    )
    assert accepted.status_code == 200

    for nick in ("Alice", "Bob"):
        data = client.get("/api/launcher/social/friends", headers=_nick(nick)).json()
        assert [f["username"] for f in data["friends"]] == ["Bob" if nick == "Alice" else "Alice"]
        assert data["incoming"] == [] and data["outgoing"] == []

    # Алиса удаляет Боба — friendships исчезают у обоих.
    removed = client.delete(f"/api/launcher/social/friends/{bob['elyId']}", headers=_nick("Alice"))
    assert removed.status_code == 200
    assert client.get("/api/launcher/social/friends", headers=_nick("Bob")).json()["friends"] == []
    assert client.get("/api/launcher/social/friends", headers=_nick("Alice")).json()["friends"] == []


def test_block_hides_chat_and_breaks_friendship(client: TestClient) -> None:
    _register(client, "Alice", "launcher-uuid-1001")
    _register(client, "Bob", "launcher-uuid-1002")
    alice_id = _register(client, "Alice", "launcher-uuid-1001")["elyId"]

    client.post("/api/launcher/social/friends/request", json={"name": "Bob"}, headers=_nick("Alice"))
    client.post("/api/launcher/social/friends/accept", json={"elyId": alice_id}, headers=_nick("Bob"))

    social._chat_last.clear()
    posted = client.post(
        "/api/launcher/social/chat",
        json={"room": "all", "text": "Привет всем!"}, headers=_nick("Alice"),
    )
    assert posted.status_code == 200
    assert posted.json()["message"]["text"] == "Привет всем!"

    blocked = client.post(
        "/api/launcher/social/blocks", json={"name": "Alice"}, headers=_nick("Bob")
    )
    assert blocked.status_code == 200
    # Блок расторг дружбу.
    assert client.get("/api/launcher/social/friends", headers=_nick("Bob")).json()["friends"] == []
    # Сообщения заблокированного не видны.
    messages = client.get("/api/launcher/social/chat", headers=_nick("Bob")).json()["messages"]
    assert messages == []
    # Но сам Боб свои сообщения видит.
    social._chat_last.clear()
    client.post("/api/launcher/social/chat", json={"room": "all", "text": "Мир!"}, headers=_nick("Bob"))
    assert len(client.get("/api/launcher/social/chat", headers=_nick("Bob")).json()["messages"]) == 1

    # С заблокированным нельзя отправить заявку в друзья.
    client.delete(f"/api/launcher/social/friends/{alice_id}", headers=_nick("Bob"))
    assert client.post(
        "/api/launcher/social/friends/request", json={"name": "Alice"}, headers=_nick("Bob")
    ).status_code == 400
    unblocked = client.delete(f"/api/launcher/social/blocks/{alice_id}", headers=_nick("Bob"))
    assert unblocked.status_code == 200
    assert client.post(
        "/api/launcher/social/friends/request", json={"name": "Alice"}, headers=_nick("Bob")
    ).status_code == 200


def test_clan_lifecycle(client: TestClient) -> None:
    _register(client, "Alice", "launcher-uuid-1001")
    _register(client, "Bob", "launcher-uuid-1002")
    _register(client, "Charlie", "launcher-uuid-1003")

    # Публичный список без входа — пусто.
    assert client.get("/api/launcher/social/clans").json()["clans"] == []

    created = client.post(
        "/api/launcher/social/clans/create",
        json={"name": "Феникс", "tag": "fx"}, headers=_nick("Alice"),
    )
    assert created.status_code == 200
    clan_id = created.json()["id"]

    # Тег только латиница/цифры; занятый тег отклоняется.
    assert client.post(
        "/api/launcher/social/clans/create",
        json={"name": "Тест", "tag": "фен"}, headers=_nick("Alice"),
    ).status_code == 400
    assert client.post(
        "/api/launcher/social/clans/create",
        json={"name": "Ещё", "tag": "FX"}, headers=_nick("Alice"),
    ).status_code == 400

    # Не в клане — приглашать нельзя; глава приглашает Боба.
    assert client.post("/api/launcher/social/clans/invite", json={"name": "Bob"},
                       headers=_nick("Bob")).status_code == 400
    assert client.post(
        "/api/launcher/social/clans/invite", json={"name": "Bob"}, headers=_nick("Alice")
    ).status_code == 200

    mine = client.get("/api/launcher/social/clans/mine", headers=_nick("Bob")).json()
    assert mine["clan"] is None and len(mine["invites"]) == 1
    assert client.post("/api/launcher/social/clans/accept", headers=_nick("Bob")).status_code == 200

    mine = client.get("/api/launcher/social/clans/mine", headers=_nick("Alice")).json()
    assert mine["clan"]["tag"] == "FX" and mine["clan"]["isLeader"] is True
    assert {m["username"] for m in mine["members"]} == {"Alice", "Bob"}

    # Третий член для проверки кика.
    client.post("/api/launcher/social/clans/invite", json={"name": "Charlie"},
                headers=_nick("Alice"))
    client.post("/api/launcher/social/clans/accept", headers=_nick("Charlie"))
    charlie_id = _register(client, "Charlie", "launcher-uuid-1003")["elyId"]
    bob_id = _register(client, "Bob", "launcher-uuid-1002")["elyId"]
    alice_id = _register(client, "Alice", "launcher-uuid-1001")["elyId"]

    # Рядовой не может кикать; главу кикнуть нельзя; глава кикает рядового.
    assert client.post("/api/launcher/social/clans/kick", json={"elyId": charlie_id},
                       headers=_nick("Bob")).status_code == 403
    assert client.post("/api/launcher/social/clans/kick", json={"elyId": alice_id},
                       headers=_nick("Alice")).status_code == 400
    assert client.post("/api/launcher/social/clans/kick", json={"elyId": charlie_id},
                       headers=_nick("Alice")).status_code == 200

    # Публичный список виден всем.
    public = client.get("/api/launcher/social/clans").json()["clans"]
    assert public[0]["name"] == "Феникс" and public[0]["members"] == 2

    # Выход главы передаёт лидерство старейшему участнику.
    left = client.post("/api/launcher/social/clans/leave", headers=_nick("Alice"))
    assert left.status_code == 200
    mine = client.get("/api/launcher/social/clans/mine", headers=_nick("Bob")).json()
    assert mine["clan"]["isLeader"] is True and mine["clan"]["rank"] == 1

    # Последний выходец — клан распускается.
    assert client.post("/api/launcher/social/clans/leave", headers=_nick("Bob")).status_code == 200
    assert client.get("/api/launcher/social/clans").json()["clans"] == []
    assert clan_id > 0 and bob_id != alice_id


def test_chat_rooms_and_ratelimit(client: TestClient) -> None:
    _register(client, "Alice", "launcher-uuid-1001")

    social._chat_last.clear()
    assert client.post("/api/launcher/social/chat",
                       json={"room": "clan", "text": "своим"}, headers=_nick("Alice")).status_code == 400
    assert client.post("/api/launcher/social/chat",
                       json={"room": "all", "text": "всем"}, headers=_nick("Alice")).status_code == 200
    # Антифлуд: второе сообщение сразу после первого — 429.
    assert client.post("/api/launcher/social/chat",
                       json={"room": "all", "text": "ещё"}, headers=_nick("Alice")).status_code == 429
    social._chat_last.clear()
    assert client.post("/api/launcher/social/chat",
                       json={"room": "all", "text": "ещё"}, headers=_nick("Alice")).status_code == 200

    messages = client.get("/api/launcher/social/chat", headers=_nick("Alice")).json()["messages"]
    assert [m["text"] for m in messages] == ["всем", "ещё"]
    # Пагинация по id.
    after = client.get(f"/api/launcher/social/chat?after={messages[0]['id']}",
                       headers=_nick("Alice")).json()["messages"]
    assert [m["text"] for m in after] == ["ещё"]
    # Без входа чат закрыт.
    assert client.get("/api/launcher/social/chat").status_code == 401


def test_clan_chat_has_tag_and_bridge_lists_members(client: TestClient, monkeypatch) -> None:
    _register(client, "Alice", "launcher-uuid-1001")
    client.post("/api/launcher/social/clans/create",
                json={"name": "Феникс", "tag": "fx"}, headers=_nick("Alice"))

    social._chat_last.clear()
    posted = client.post("/api/launcher/social/chat",
                         json={"room": "clan", "text": "своим"}, headers=_nick("Alice"))
    assert posted.json()["message"]["tag"] == "FX"
    messages = client.get("/api/launcher/social/chat?room=clan", headers=_nick("Alice")).json()["messages"]
    assert messages[0]["tag"] == "FX" and messages[0]["me"] is True

    # Мост префиксов: без токена 403, с токеном — состав кланов.
    assert client.get("/api/launcher/social/bridge/clan-prefixes").status_code == 403
    assert client.get("/api/launcher/social/bridge/clan-prefixes?token=wrong").status_code == 403
    bridge = client.get("/api/launcher/social/bridge/clan-prefixes?token=bridge-secret").json()
    assert bridge["players"] == [{"username": "Alice", "tag": "FX"}]