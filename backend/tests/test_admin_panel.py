# -*- coding: utf-8 -*-
"""Тесты админ-панели и серверной экономики (launcher_id, баны, промокоды, кейсы)."""
import base64
import hashlib
import os

import pytest
from fastapi.testclient import TestClient

import admin_panel
import app as backend
import ely_auth
import security
import store
import totp

ADMIN_PASS = "Panel-Secret-123"


@pytest.fixture
def db(tmp_path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(store, "DB_PATH", str(tmp_path / "admin.db"))
    monkeypatch.setattr(admin_panel, "CASES_FILE", str(tmp_path / "cases.json"))
    # Все новые файлы админки — тоже во временную папку, чтобы тесты не трогали data/.
    monkeypatch.setattr(admin_panel, "TOTP_FILE", str(tmp_path / "totp.key"))
    monkeypatch.setattr(admin_panel, "COSMETICS_FILE", str(tmp_path / "cosmetics.json"))
    monkeypatch.setattr(admin_panel, "COSMETICS_DIR", str(tmp_path / "cosmetics"))
    monkeypatch.setattr(admin_panel, "EVENTS_DIR", str(tmp_path / "events"))
    admin_panel.init_db()
    return store


@pytest.fixture
def password_file(tmp_path, monkeypatch: pytest.MonkeyPatch):
    path = tmp_path / "admin_password.txt"
    path.write_text("# пароль админки\n\n  Panel-Secret-123  \n", encoding="utf-8")
    monkeypatch.setattr(admin_panel, "PASSWORD_FILE", str(path))
    admin_panel._attempts.clear()
    return str(path)


@pytest.fixture
def client(password_file, db, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    security.reset_rate_limit()
    monkeypatch.setattr(admin_panel, "_write_limiter", security.RateLimiter(10000, 60.0))
    monkeypatch.setattr(admin_panel, "_feedback_limiter", security.RateLimiter(10000, 60.0))
    return TestClient(backend.app, client=("127.0.0.1", 50000))


@pytest.fixture
def admin_token(client: TestClient) -> str:
    response = client.post("/api/launcher/panel/login", json={"password": ADMIN_PASS})
    assert response.status_code == 200
    return response.json()["token"]


def _expected_offline_uuid(nick: str) -> str:
    """Независимый пересчёт по спецификации: MD5("OfflinePlayer:<nick>"), UUID v3-биты."""
    digest = bytearray(hashlib.md5(f"OfflinePlayer:{nick}".encode("utf-8")).digest())
    digest[6] = (digest[6] & 0x0F) | 0x30
    digest[8] = (digest[8] & 0x3F) | 0x80
    hex_str = digest.hex()
    return f"{hex_str[0:8]}-{hex_str[8:12]}-{hex_str[12:16]}-{hex_str[16:20]}-{hex_str[20:32]}"


# ---------------------------------------------------------------------------
# Пиратка: UUID лаунчера и регистрация
# ---------------------------------------------------------------------------


def test_offline_uuid_matches_minecraft_algorithm(db) -> None:
    for nick in ["Player", "Steve123", "BloodRayT"]:
        assert ely_auth.offline_uuid(nick) == _expected_offline_uuid(nick)
    assert ely_auth.offline_uuid("Player") == ely_auth.offline_uuid("Player")
    assert ely_auth.offline_uuid("Player") != ely_auth.offline_uuid("player")
    uuid_value = ely_auth.offline_uuid("Player")
    assert uuid_value[14] == "3"  # версия UUID v3
    assert uuid_value[19] in "89ab"  # RFC 4122-вариант


def test_register_offline_player(client: TestClient, db) -> None:
    response = client.post(
        "/api/launcher/economy/register",
        json={"launcherId": "launcher-uuid-0001", "version": "0.12.0"},
        headers={"x-offline-nick": "PiratNick"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    assert body["account"] == "offline"
    assert body["username"] == "PiratNick"
    assert body["elyId"] == _expected_offline_uuid("PiratNick")
    assert body["launcherId"] == "launcher-uuid-0001"
    assert body["banned"] is False


def test_register_ely_player(client: TestClient, db, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        ely_auth, "verify", lambda token: {"sub": "ely-account-42", "preferred_username": "ElyPlayer"}
    )
    response = client.post(
        "/api/launcher/economy/register",
        json={"launcherId": "launcher-uuid-0002", "version": "0.12.0"},
        headers={"authorization": "Bearer fake-ely-jwt"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["account"] == "ely"
    assert body["elyId"] == "ely-account-42"
    assert body["username"] == "ElyPlayer"


def test_register_rejects_bad_launcher_id(client: TestClient, db) -> None:
    response = client.post(
        "/api/launcher/economy/register",
        json={"launcherId": "x", "version": ""},
        headers={"x-offline-nick": "PiratNick"},
    )
    assert response.status_code in (400, 422)


def test_economy_requires_identity(client: TestClient, db) -> None:
    assert client.get("/api/launcher/economy/me").status_code == 401
    assert client.post(
        "/api/launcher/economy/register", json={"launcherId": "launcher-uuid-0003"}
    ).status_code == 401


def test_offline_nick_validation(client: TestClient, db) -> None:
    # Ник с недопустимыми символами (заголовок HTTP — только ASCII).
    response = client.post(
        "/api/launcher/economy/register",
        json={"launcherId": "launcher-uuid-0004"},
        headers={"x-offline-nick": "ab!"},
    )
    assert response.status_code == 400


# ---------------------------------------------------------------------------
# Бан: блокировка лаунчера и экономики
# ---------------------------------------------------------------------------


def _register_offline(client: TestClient, nick: str, launcher_id: str) -> dict:
    response = client.post(
        "/api/launcher/economy/register",
        json={"launcherId": launcher_id, "version": "0.12.0"},
        headers={"x-offline-nick": nick},
    )
    assert response.status_code == 200
    return response.json()


def test_ban_blocks_economy_and_launch(client: TestClient, db, admin_token: str) -> None:
    player = _register_offline(client, "BanMe", "launcher-uuid-0100")
    ely_id = player["elyId"]
    headers = {"authorization": f"Bearer {admin_token}"}

    banned = client.post(
        f"/api/launcher/panel/players/{ely_id}/ban",
        json={"banned": True, "reason": "Читерство", "hours": 24},
        headers=headers,
    )
    assert banned.status_code == 200
    assert banned.json()["banned"] is True

    me = client.get("/api/launcher/economy/me", headers={"x-offline-nick": "BanMe"}).json()
    assert me["banned"] is True
    assert me["banReason"] == "Читерство"
    assert me["banExpires"] > 0

    assert client.post(
        "/api/launcher/economy/daily", headers={"x-offline-nick": "BanMe"}
    ).status_code == 403
    assert client.post(
        "/api/launcher/economy/promo",
        json={"code": "ANYCODE"},
        headers={"x-offline-nick": "BanMe"},
    ).status_code == 403
    assert client.post(
        "/api/launcher/economy/cases/open",
        json={"caseId": "starter"},
        headers={"x-offline-nick": "BanMe"},
    ).status_code == 403

    # Регистрация при бане работает — лаунчер должен узнать о блокировке.
    again = _register_offline(client, "BanMe", "launcher-uuid-0100")
    assert again["banned"] is True
    assert again["banReason"] == "Читерство"

    # Разбан — доступ восстановлен.
    unbanned = client.post(
        f"/api/launcher/panel/players/{ely_id}/ban",
        json={"banned": False},
        headers=headers,
    )
    assert unbanned.status_code == 200
    me = client.get("/api/launcher/economy/me", headers={"x-offline-nick": "BanMe"}).json()
    assert me["banned"] is False
    assert client.post("/api/launcher/economy/daily", headers={"x-offline-nick": "BanMe"}).status_code == 200


def test_expired_ban_is_swept(client: TestClient, db, admin_token: str) -> None:
    player = _register_offline(client, "TempBan", "launcher-uuid-0101")
    ely_id = player["elyId"]
    headers = {"authorization": f"Bearer {admin_token}"}
    # Бан уже с истёкшим сроком: ставим ban_expires в прошлое напрямую.
    client.post(
        f"/api/launcher/panel/players/{ely_id}/ban",
        json={"banned": True, "reason": "Пробный", "hours": 1},
        headers=headers,
    )
    with store.connect() as conn:
        conn.execute(
            "UPDATE players SET ban_expires = ? WHERE ely_id = ?", (store.now() - 10, ely_id)
        )
    me = client.get("/api/launcher/economy/me", headers={"x-offline-nick": "TempBan"}).json()
    assert me["banned"] is False


def test_register_records_launcher_pc(client: TestClient, db) -> None:
    response = client.post(
        "/api/launcher/economy/register",
        json={
            "launcherId": "launcher-uuid-0105",
            "version": "0.12.0",
            "pc": "windows x86_64, ПК TEST-PC, CPU 8 потоков",
        },
        headers={"x-offline-nick": "PcGuy"},
    )
    assert response.status_code == 200
    with store.connect() as conn:
        row = conn.execute(
            "SELECT * FROM launchers WHERE launcher_id = ?", ("launcher-uuid-0105",)
        ).fetchone()
    assert row is not None
    assert row["username"] == "PcGuy"
    assert row["pc"] == "windows x86_64, ПК TEST-PC, CPU 8 потоков"
    assert row["version"] == "0.12.0"
    assert row["ely_id"] == _expected_offline_uuid("PcGuy")


def test_ban_by_launcher_id_blocks_register(client: TestClient, db, admin_token: str) -> None:
    player = _register_offline(client, "LauncherBan", "launcher-uuid-0110")
    headers = {"authorization": f"Bearer {admin_token}"}

    banned = client.post(
        "/api/launcher/panel/launchers/ban",
        json={"launcherId": "launcher-uuid-0110", "banned": True, "reason": "Читерство"},
        headers=headers,
    )
    assert banned.status_code == 200
    assert banned.json()["banned"] is True

    # Та же установка registering → banned (лаунчер покажет окно блокировки).
    again = _register_offline(client, "LauncherBan", "launcher-uuid-0110")
    assert again["banned"] is True
    assert again["banReason"] == "Читерство"
    # Бан по id также гасит аккаунт игрока — блокировка полная.
    other = _register_offline(client, "LauncherBan", "launcher-uuid-0111")
    assert other["banned"] is True

    # Разбан по launcher-ID снимает бан и установки, и аккаунта.
    unbanned = client.post(
        "/api/launcher/panel/launchers/ban",
        json={"launcherId": "launcher-uuid-0110", "banned": False},
        headers=headers,
    )
    assert unbanned.status_code == 200
    clean = _register_offline(client, "LauncherBan", "launcher-uuid-0110")
    assert clean["banned"] is False


def test_ban_by_username_blocks_all_installations(client: TestClient, db, admin_token: str) -> None:
    _register_offline(client, "NickBan", "launcher-uuid-0120")
    _register_offline(client, "NickBan", "launcher-uuid-0121")
    headers = {"authorization": f"Bearer {admin_token}"}

    banned = client.post(
        "/api/launcher/panel/launchers/ban",
        json={"username": "NickBan", "banned": True, "reason": "Обман", "hours": 48},
        headers=headers,
    )
    assert banned.status_code == 200
    assert banned.json()["banExpires"] > 0

    for lid in ("launcher-uuid-0120", "launcher-uuid-0121"):
        again = _register_offline(client, "NickBan", lid)
        assert again["banned"] is True
        assert again["banReason"] == "Обман"

    # Разбан по нику снимает бан со всех установок игрока.
    client.post(
        "/api/launcher/panel/launchers/ban",
        json={"username": "NickBan", "banned": False},
        headers=headers,
    )
    for lid in ("launcher-uuid-0120", "launcher-uuid-0121"):
        clean = _register_offline(client, "NickBan", lid)
        assert clean["banned"] is False


def test_ban_list_endpoint(client: TestClient, db, admin_token: str) -> None:
    headers = {"authorization": f"Bearer {admin_token}"}
    assert client.get("/api/launcher/panel/bans").status_code == 401

    player = _register_offline(client, "ListBan", "launcher-uuid-0130")
    ely_id = player["elyId"]
    assert client.get("/api/launcher/panel/bans", headers=headers).json()["players"] == []

    client.post(
        f"/api/launcher/panel/players/{ely_id}/ban",
        json={"banned": True, "reason": "Список"},
        headers=headers,
    )
    data = client.get("/api/launcher/panel/bans", headers=headers).json()
    assert [p["username"] for p in data["players"]] == ["ListBan"]
    # Бан игрока зеркалился на его установку.
    assert [l["launcher_id"] for l in data["launchers"]] == ["launcher-uuid-0130"]

    # Разбан из бан-листа (кнопка у установки) снимает обе записи.
    client.post(
        "/api/launcher/panel/launchers/ban",
        json={"launcherId": "launcher-uuid-0130", "banned": False},
        headers=headers,
    )
    data = client.get("/api/launcher/panel/bans", headers=headers).json()
    assert data["players"] == []
    assert data["launchers"] == []


# ---------------------------------------------------------------------------
# Панель: вход, статистика, монеты, промокоды, кейсы
# ---------------------------------------------------------------------------


def test_panel_login_and_stats(client: TestClient, db) -> None:
    assert client.post("/api/launcher/panel/login", json={"password": "wrong"}).status_code == 401
    assert client.get("/api/launcher/panel/stats").status_code == 401

    _register_offline(client, "StatOne", "launcher-uuid-0200")
    token = _admin_token(client)
    stats = client.get("/api/launcher/panel/stats", headers={"authorization": f"Bearer {token}"}).json()
    assert stats["players"] >= 1
    assert stats["generatedAt"] > 0


def _admin_token(client: TestClient) -> str:
    """Токен админки для тестов, где фикстура не используется."""
    return client.post("/api/launcher/panel/login", json={"password": ADMIN_PASS}).json()["token"]


def test_admin_balance_gift_and_transaction_log(client: TestClient, db) -> None:
    player = _register_offline(client, "RichPlayer", "launcher-uuid-0300")
    ely_id = player["elyId"]
    headers = {"authorization": f"Bearer {_admin_token(client)}"}

    topped = client.post(
        f"/api/launcher/panel/players/{ely_id}/balance",
        json={"delta": 1000, "reason": "Тестовое начисление"},
        headers=headers,
    )
    assert topped.status_code == 200
    assert topped.json()["coins"] == 1000

    gift = client.post(
        f"/api/launcher/panel/players/{ely_id}/gift",
        json={"kind": "coins", "amount": 500, "message": "Подарок"},
        headers=headers,
    )
    assert gift.status_code == 200
    assert gift.json()["coins"] == 1500

    overspend = client.post(
        f"/api/launcher/panel/players/{ely_id}/balance",
        json={"delta": -99999, "reason": "Проверка нуля"},
        headers=headers,
    )
    assert overspend.status_code == 400

    card = client.get(f"/api/launcher/panel/players/{ely_id}", headers=headers).json()
    kinds = [tx["kind"] for tx in card["transactions"]]
    assert "admin" in kinds and "gift" in kinds


def test_panel_coins_grant_manual(client: TestClient, db) -> None:
    """Ручная выдача монет с вкладки «Монеты»: по нику и по launcher id."""
    player = _register_offline(client, "GrantMe", "launcher-uuid-0310")
    ely_id = player["elyId"]
    headers = {"authorization": f"Bearer {_admin_token(client)}"}

    by_nick = client.post("/api/launcher/panel/coins/grant",
                          json={"target": "GrantMe", "amount": 700, "reason": "За конкурс"},
                          headers=headers)
    assert by_nick.status_code == 200
    assert by_nick.json()["coins"] == 700
    assert by_nick.json()["username"] == "GrantMe"

    # По launcher id, снятие части суммы.
    take = client.post("/api/launcher/panel/coins/grant",
                       json={"target": ely_id, "amount": -200, "reason": "Комиссия"},
                       headers=headers)
    assert take.status_code == 200
    assert take.json()["coins"] == 500

    # Ноль и неизвестный игрок отклоняются.
    assert client.post("/api/launcher/panel/coins/grant",
                       json={"target": "GrantMe", "amount": 0, "reason": "Проверка"},
                       headers=headers).status_code == 400
    assert client.post("/api/launcher/panel/coins/grant",
                       json={"target": "NoSuchPlayer", "amount": 10, "reason": "Проверка"},
                       headers=headers).status_code == 404

    # Снятие больше баланса — отказ.
    assert client.post("/api/launcher/panel/coins/grant",
                       json={"target": "GrantMe", "amount": -9999, "reason": "Проверка"},
                       headers=headers).status_code == 400

    # Транзакция вида «admin» с указанием автора.
    card = client.get(f"/api/launcher/panel/players/{ely_id}", headers=headers).json()
    admin_tx = [t for t in card["transactions"] if t["kind"] == "admin"]
    assert admin_tx and admin_tx[0]["actor"] == "admin"


def test_cosmetics_icon_kind(client: TestClient, db, admin_token: str) -> None:
    """Категория «значок» (icon) принимается админкой и видна в каталоге."""
    headers = {"authorization": f"Bearer {admin_token}"}
    created = client.post(
        "/api/launcher/panel/cosmetics",
        json={"id": "test-badge", "kind": "icon", "title": "Тестовый значок",
              "price": 1000, "rarity": "rare", "image": TEST_PNG_BASE64},
        headers=headers,
    )
    assert created.status_code == 200
    assert created.json()["item"]["itemKey"] == "icon:test-badge"

    listing = client.get("/api/launcher/panel/cosmetics", headers=headers).json()
    assert "icon" in listing["kinds"]
    assert any(i["id"] == "test-badge" and i["kind"] == "icon" for i in listing["items"])

    # Неизвестная категория отклоняется.
    assert client.post(
        "/api/launcher/panel/cosmetics",
        json={"id": "bad-kind-1", "kind": "cape", "title": "X", "image": TEST_PNG_BASE64},
        headers=headers,
    ).status_code == 422

    client.delete("/api/launcher/panel/cosmetics/test-badge", headers=headers)


def test_themes_panel_upload_list_delete(client: TestClient, db, admin_token: str) -> None:
    """Тестовое окно «Темы»: загрузка, список, публичная выдача, удаление."""
    headers = {"authorization": f"Bearer {admin_token}"}
    listing = client.get("/api/launcher/panel/themes", headers=headers).json()
    assert listing["bases"], "Базы тем не настроены"

    theme = {"id": "panel-test-theme", "name": "Тест панели", "base": "copper",
             "colors": {"accent": "#ff8a1e"}}
    saved = client.post("/api/launcher/panel/themes", json={"themes": [theme]}, headers=headers)
    try:
        assert saved.status_code == 200
        assert saved.json()["saved"] == ["panel-test-theme"]

        # Тема видна в публичном списке, который скачивает лаунчер.
        public = client.get("/api/launcher/themes").json()
        assert any(t["id"] == "panel-test-theme" for t in public["themes"])

        # Неверная база отклоняется.
        bad = client.post("/api/launcher/panel/themes",
                          json={"themes": [{"id": "bad-theme-x", "base": "nope"}]},
                          headers=headers)
        assert bad.status_code == 400

        # Удаление убирает тему из индекса.
        removed = client.delete("/api/launcher/panel/themes/panel-test-theme", headers=headers)
        assert removed.status_code == 200
        public = client.get("/api/launcher/themes").json()
        assert not any(t["id"] == "panel-test-theme" for t in public["themes"])
    finally:
        client.delete("/api/launcher/panel/themes/panel-test-theme", headers=headers)
        client.delete("/api/launcher/panel/themes/bad-theme-x", headers=headers)


def test_promo_code_flow(client: TestClient, db) -> None:
    _register_offline(client, "PromoUser", "launcher-uuid-0400")
    headers = {"authorization": f"Bearer {_admin_token(client)}"}
    saved = client.post(
        "/api/launcher/panel/promo",
        json={"code": "start250", "rewardKind": "coins", "rewardAmount": 250, "maxUses": 5},
        headers=headers,
    )
    assert saved.status_code == 200

    redeemed = client.post(
        "/api/launcher/economy/promo",
        json={"code": "start250"},
        headers={"x-offline-nick": "PromoUser"},
    )
    assert redeemed.status_code == 200
    assert redeemed.json()["coins"] == 250

    again = client.post(
        "/api/launcher/economy/promo",
        json={"code": "start250"},
        headers={"x-offline-nick": "PromoUser"},
    )
    assert again.status_code == 409  # per-account: один раз с аккаунта

    unknown = client.post(
        "/api/launcher/economy/promo",
        json={"code": "NOPE123"},
        headers={"x-offline-nick": "PromoUser"},
    )
    assert unknown.status_code == 404


def test_case_open_deducts_coins_and_grants_prize(client: TestClient, db) -> None:
    player = _register_offline(client, "CaseOpener", "launcher-uuid-0500")
    ely_id = player["elyId"]
    headers = {"authorization": f"Bearer {_admin_token(client)}"}
    topped = client.post(
        f"/api/launcher/panel/players/{ely_id}/balance",
        json={"delta": 1000, "reason": "На кейсы"},
        headers=headers,
    )
    assert topped.json()["coins"] == 1000

    opened = client.post(
        "/api/launcher/economy/cases/open",
        json={"caseId": "starter"},
        headers={"x-offline-nick": "CaseOpener"},
    )
    assert opened.status_code == 200
    body = opened.json()
    assert body["prize"]["kind"] in ("coins", "item")
    # Стоимость кейса 100: баланс = 1000 - 100 + выигрыш (монеты) или 900 (предмет).
    prize_amount = body["prize"]["amount"] if body["prize"]["kind"] == "coins" else 0
    assert body["coins"] == 900 + prize_amount

    # premium стоит 500 — откроем его, пока монет хватает.
    premium = client.post(
        "/api/launcher/economy/cases/open",
        json={"caseId": "premium"},
        headers={"x-offline-nick": "CaseOpener"},
    )
    assert premium.status_code == 200
    # Проверка нехватки: обнулим баланс админом и попробуем снова.
    client.post(
        f"/api/launcher/panel/players/{ely_id}/balance",
        json={"delta": -premium.json()["coins"], "reason": "Обнуление для теста"},
        headers=headers,
    )
    too_poor = client.post(
        "/api/launcher/economy/cases/open",
        json={"caseId": "starter"},
        headers={"x-offline-nick": "CaseOpener"},
    )
    assert too_poor.status_code == 400
    assert "Не хватает" in too_poor.json()["detail"]


def test_daily_cooldown(client: TestClient, db) -> None:
    _register_offline(client, "DailyGuy", "launcher-uuid-0600")
    first = client.post("/api/launcher/economy/daily", headers={"x-offline-nick": "DailyGuy"})
    assert first.status_code == 200
    assert first.json()["coins"] >= admin_panel.DAILY_COINS
    second = client.post("/api/launcher/economy/daily", headers={"x-offline-nick": "DailyGuy"})
    assert second.status_code == 429


def test_stats_counts_ely_and_offline_together(client: TestClient, db, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        ely_auth, "verify", lambda token: {"sub": "ely-stat-1", "preferred_username": "StatEly"}
    )
    _register_offline(client, "StatPirat", "launcher-uuid-0700")
    client.post(
        "/api/launcher/economy/register",
        json={"launcherId": "launcher-uuid-0701", "version": "0.12.0"},
        headers={"authorization": "Bearer fake"},
    )
    token = _admin_token(client)
    stats = client.get("/api/launcher/panel/stats", headers={"authorization": f"Bearer {token}"}).json()
    assert stats["players"] >= 2
    players = client.get(
        "/api/launcher/panel/players", params={"q": "Stat"}, headers={"authorization": f"Bearer {token}"}
    ).json()
    accounts = {player["account"] for player in players["players"]}
    assert accounts == {"ely", "offline"}


def test_admin_endpoints_require_token(client: TestClient, db) -> None:
    for path in ["/api/launcher/panel/stats", "/api/launcher/panel/players", "/api/launcher/admin/online"]:
        assert client.get(path).status_code in (401, 503)
    assert client.post("/api/launcher/admin/notices", json={"message": "хак"}).status_code in (401, 503)


# ---------------------------------------------------------------------------
# Двухфакторная аутентификация (TOTP)
# ---------------------------------------------------------------------------


def test_totp_code_roundtrip_and_window() -> None:
    secret = totp.generate_secret()
    ts = 1_700_000_000.0
    code = totp.current_code(secret, ts)
    assert len(code) == 6 and code.isdigit()
    # Тот же шаг и соседние (±30 секунд) — код принимается.
    assert totp.verify(secret, code, ts)
    assert totp.verify(secret, code, ts + 29)
    assert totp.verify(secret, totp.current_code(secret, ts + 30), ts)
    assert totp.verify(secret, totp.current_code(secret, ts - 30), ts)
    # Через два шага (60+ секунд) старый код уже не действует.
    assert not totp.verify(secret, code, ts + 90)
    # Мусор отклоняется детерминированно.
    assert not totp.verify(secret, "12345")
    assert not totp.verify(secret, "abcdef")
    assert not totp.verify(secret, "")
    # Детерминированность: один счётчик → один код.
    assert totp.code_at(secret, 123) == totp.code_at(secret, 123)
    assert "otpauth://totp/" in totp.otpauth_url(secret)


def test_2fa_enroll_confirm_disable_flow(client: TestClient, db,
                                         monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(admin_panel, "LOGIN_LIMIT", 100)
    # До включения 2FA вход по одному паролю.
    assert client.post("/api/launcher/panel/login",
                       json={"password": ADMIN_PASS}).status_code == 200

    enrolled = client.post("/api/launcher/panel/2fa/enroll", json={"password": ADMIN_PASS})
    assert enrolled.status_code == 200
    secret = enrolled.json()["secret"]
    assert enrolled.json()["otpauthUrl"].startswith("otpauth://totp/")
    # enrol не включает 2FA сам — вход всё ещё по паролю.
    assert client.post("/api/launcher/panel/login",
                       json={"password": ADMIN_PASS}).status_code == 200

    # Подтверждение с неверным кодом секрет не сохраняет.
    assert client.post("/api/launcher/panel/2fa/confirm",
                       json={"password": ADMIN_PASS, "secret": secret, "code": "000000"}
                       ).status_code in (401, 403)
    assert client.post("/api/launcher/panel/login",
                       json={"password": ADMIN_PASS}).status_code == 200

    # Верный код — 2FA включена.
    code = totp.current_code(secret)
    confirmed = client.post("/api/launcher/panel/2fa/confirm",
                            json={"password": ADMIN_PASS, "secret": secret, "code": code})
    assert confirmed.status_code == 200 and confirmed.json()["enabled"] is True

    # Вход без кода запрещён (403), с неверным — 401, с верным — токен.
    assert client.post("/api/launcher/panel/login",
                       json={"password": ADMIN_PASS}).status_code == 403
    assert client.post("/api/launcher/panel/login",
                       json={"password": ADMIN_PASS, "code": "111111"}).status_code in (401, 403)
    login = client.post("/api/launcher/panel/login",
                        json={"password": ADMIN_PASS, "code": code})
    assert login.status_code == 200 and login.json()["twoFa"] is True
    token = login.json()["token"]

    status = client.get("/api/launcher/panel/2fa/status",
                        headers={"authorization": f"Bearer {token}"})
    assert status.json()["enabled"] is True

    # Выключение: неверный код не выключает, верный — выключает.
    assert client.post("/api/launcher/panel/2fa/disable",
                       json={"password": ADMIN_PASS, "code": "222222"}).status_code in (401, 403)
    disabled = client.post("/api/launcher/panel/2fa/disable",
                           json={"password": ADMIN_PASS, "code": totp.current_code(secret)})
    assert disabled.status_code == 200 and disabled.json()["enabled"] is False
    assert client.post("/api/launcher/panel/login",
                       json={"password": ADMIN_PASS}).status_code == 200


def test_2fa_qrcode_endpoint(client: TestClient, db, admin_token: str) -> None:
    headers = {"authorization": f"Bearer {admin_token}"}
    secret = client.post("/api/launcher/panel/2fa/enroll", json={"password": ADMIN_PASS}).json()["secret"]
    qr = client.post("/api/launcher/panel/2fa/qrcode", json={"secret": secret}, headers=headers)
    assert qr.status_code == 200
    svg = qr.json()["svg"]
    assert svg.lstrip().startswith(("<svg", "<?xml"))
    assert "svg" in svg
    # Некорректный секрет — 400, запрос без сессии — 401.
    assert client.post("/api/launcher/panel/2fa/qrcode", json={"secret": "нет-такого"},
                       headers=headers).status_code == 400
    assert client.post("/api/launcher/panel/2fa/qrcode", json={"secret": secret}).status_code == 401


# ---------------------------------------------------------------------------
# Учётки дополнительных администраторов
# ---------------------------------------------------------------------------


def test_admin_users_crud_and_sessions(client: TestClient, db, admin_token: str) -> None:
    admin_panel.LOGIN_LIMIT = 100
    headers = {"authorization": f"Bearer {admin_token}"}

    # Создание учётки.
    created = client.post("/api/launcher/panel/admins",
                          json={"login": "helper", "password": "Helper-Pass-123"}, headers=headers)
    assert created.status_code == 200
    user_id = created.json()["admin"]["id"]
    # Дубликат логина — 409.
    assert client.post("/api/launcher/panel/admins",
                       json={"login": "helper", "password": "Other-Pass-123"},
                       headers=headers).status_code == 409

    # Вход доп. админа по логину+паролю; /panel/me отдаёт его логин.
    login = client.post("/api/launcher/panel/login",
                        json={"login": "helper", "password": "Helper-Pass-123"})
    assert login.status_code == 200
    body = login.json()
    assert body["subject"].startswith("u") and body["login"] == "helper"
    user_headers = {"authorization": f"Bearer {body['token']}"}
    me = client.get("/api/launcher/panel/me", headers=user_headers)
    assert me.json()["login"] == "helper"

    # Доп. админ не управляет учётками.
    assert client.get("/api/launcher/panel/admins", headers=user_headers).status_code == 403

    # Смена пароля гасит сессию доп. админа; вход по старому паролю — 401.
    assert client.post(f"/api/launcher/panel/admins/{user_id}/password",
                       json={"password": "New-Pass-456789"}, headers=headers).status_code == 200
    assert client.get("/api/launcher/panel/me", headers=user_headers).status_code == 401
    assert client.post("/api/launcher/panel/login",
                       json={"login": "helper", "password": "Helper-Pass-123"}).status_code == 401
    assert client.post("/api/launcher/panel/login",
                       json={"login": "helper", "password": "New-Pass-456789"}).status_code == 200

    # Выключение гасит сессию; включение возвращает доступ.
    assert client.post(f"/api/launcher/panel/admins/{user_id}/active",
                       json={"active": False}, headers=headers).status_code == 200
    assert client.get("/api/launcher/panel/me", headers=user_headers).status_code == 401
    assert client.post(f"/api/launcher/panel/admins/{user_id}/active",
                       json={"active": True}, headers=headers).status_code == 200

    # Удаление: учётки нет, сессии гаснут.
    assert client.delete(f"/api/launcher/panel/admins/{user_id}", headers=headers).status_code == 200
    assert client.get("/api/launcher/panel/me", headers=user_headers).status_code == 401
    assert client.post("/api/launcher/panel/login",
                       json={"login": "helper", "password": "New-Pass-456789"}).status_code == 401

    # Выход убивает сессию главного админа.
    assert client.post("/api/launcher/panel/logout", headers=headers).status_code == 200
    assert client.get("/api/launcher/panel/me", headers=headers).status_code == 401


def test_admin_users_reject_weak_login(client: TestClient, db, admin_token: str) -> None:
    headers = {"authorization": f"Bearer {admin_token}"}
    # Логин — только строчные буквы/цифры/_ . -, пароль — не короче 10.
    assert client.post("/api/launcher/panel/admins",
                       json={"login": "Bad Login", "password": "Helper-Pass-123"},
                       headers=headers).status_code == 422
    assert client.post("/api/launcher/panel/admins",
                       json={"login": "helper", "password": "short"},
                       headers=headers).status_code == 422


# ---------------------------------------------------------------------------
# Безопасность: хэш главного пароля, журнал входов, сброс по ссылке
# ---------------------------------------------------------------------------


def test_master_password_file_can_be_hash(password_file, db) -> None:
    """Файл главного пароля может хранить PBKDF2-хэш вместо открытого текста."""
    stored = admin_panel._hash_password("Hashed-Secret-123")
    with open(password_file, "w", encoding="utf-8") as handle:
        handle.write(stored + "\n")
    client = TestClient(backend.app, client=("127.0.0.1", 50001))
    # Открытый текст старого пароля больше не подходит.
    assert client.post("/api/launcher/panel/login",
                       json={"password": ADMIN_PASS}).status_code == 401
    ok = client.post("/api/launcher/panel/login", json={"password": "Hashed-Secret-123"})
    assert ok.status_code == 200
    # В файле нет открытого текста — только хэш.
    with open(password_file, "r", encoding="utf-8") as handle:
        assert "Hashed-Secret-123" not in handle.read()


def test_security_events_log_failed_logins(client: TestClient, db, admin_token: str) -> None:
    """Неудачные входы попадают в журнал безопасности; он виден админу."""
    admin_panel.LOGIN_LIMIT = 100
    client.post("/api/launcher/panel/login", json={"password": "totally-wrong"})
    client.post("/api/launcher/panel/login", json={"login": "ghost", "password": "whatever-123"})
    headers = {"authorization": f"Bearer {admin_token}"}
    events = client.get("/api/launcher/panel/security-events", headers=headers)
    assert events.status_code == 200
    names = [e["event"] for e in events.json()["events"]]
    assert "master_login_failed" in names
    assert "admin_login_failed" in names
    assert "login_ok" in names
    # Без сессии журнал недоступен.
    assert client.get("/api/launcher/panel/security-events").status_code == 401


def test_admin_reset_link_one_time(client: TestClient, db, admin_token: str) -> None:
    """Одноразовая ссылка сброса: выдаёт master, использует сам админ, повторно — нельзя."""
    admin_panel.LOGIN_LIMIT = 100
    headers = {"authorization": f"Bearer {admin_token}"}
    created = client.post("/api/launcher/panel/admins",
                          json={"login": "linker", "password": "First-Pass-123"}, headers=headers)
    user_id = created.json()["admin"]["id"]

    # Ссылку выдаёт только master.
    forbidden = client.post(f"/api/launcher/panel/admins/{user_id}/reset-link",
                            headers={"authorization": "Bearer bogus"})
    assert forbidden.status_code == 401
    issued = client.post(f"/api/launcher/panel/admins/{user_id}/reset-link", headers=headers)
    assert issued.status_code == 200
    body = issued.json()
    token, link = body["token"], body["link"]
    assert "reset=" in link

    # Смена пароля по ссылке (публичный эндпоинт, без сессии).
    reset = client.post("/api/launcher/panel/reset-password",
                        json={"token": token, "password": "Second-Pass-456"})
    assert reset.status_code == 200
    # Старый пароль больше не работает, новый — да.
    assert client.post("/api/launcher/panel/login",
                       json={"login": "linker", "password": "First-Pass-123"}).status_code == 401
    assert client.post("/api/launcher/panel/login",
                       json={"login": "linker", "password": "Second-Pass-456"}).status_code == 200

    # Повторное использование той же ссылки — отказ.
    again = client.post("/api/launcher/panel/reset-password",
                        json={"token": token, "password": "Third-Pass-789"})
    assert again.status_code == 400
    # Мусорный токен — отказ.
    bad = client.post("/api/launcher/panel/reset-password",
                      json={"token": "x" * 43, "password": "Fourth-Pass-123"})
    assert bad.status_code == 400
    # Новая ссылка гасит старую невыданную: выдаём ещё раз и используем.
    issued2 = client.post(f"/api/launcher/panel/admins/{user_id}/reset-link", headers=headers)
    assert issued2.status_code == 200
    ok2 = client.post("/api/launcher/panel/reset-password",
                      json={"token": issued2.json()["token"], "password": "Fifth-Pass-123"})
    assert ok2.status_code == 200


def test_master_password_change_invalidates_sessions(client: TestClient, db, password_file) -> None:
    """Смена главного пароля: старая сессия гаснет, файл хранит новый хэш."""
    admin_panel.LOGIN_LIMIT = 100
    login = client.post("/api/launcher/panel/login", json={"password": ADMIN_PASS})
    assert login.status_code == 200
    headers = {"authorization": f"Bearer {login.json()['token']}"}

    bad = client.post("/api/launcher/panel/master-password",
                      json={"current": "wrong-pass", "new_password": "Brand-New-12345"},
                      headers=headers)
    assert bad.status_code == 403

    ok = client.post("/api/launcher/panel/master-password",
                     json={"current": ADMIN_PASS, "new_password": "Brand-New-12345"},
                     headers=headers)
    assert ok.status_code == 200
    # Старая сессия недействительна (мастер-подпись считается от нового значения файла).
    assert client.get("/api/launcher/panel/me", headers=headers).status_code == 401
    # В файле — хэш, открытого текста нет.
    with open(password_file, "r", encoding="utf-8") as handle:
        content = handle.read()
    assert content.startswith("#") and "pbkdf2$" in content
    assert ADMIN_PASS not in content and "Brand-New-12345" not in content
    # Вход по новому паролю работает.
    assert client.post("/api/launcher/panel/login",
                       json={"password": "Brand-New-12345"}).status_code == 200
    assert client.post("/api/launcher/panel/login", json={"password": ADMIN_PASS}).status_code == 401


# ---------------------------------------------------------------------------
# Кейсы: управление из панели
# ---------------------------------------------------------------------------


def test_panel_cases_save_and_replacement(client: TestClient, db, admin_token: str) -> None:
    headers = {"authorization": f"Bearer {admin_token}"}
    default = client.get("/api/launcher/panel/cases", headers=headers).json()
    assert [c["id"] for c in default["cases"]] == ["starter", "premium"]

    custom = [{"id": "my-case", "title": "Мой кейс", "desc": "Тест", "cost": 50,
               "prizes": [{"kind": "coins", "amount": 10, "weight": 1, "label": "10 FT"}]}]
    saved = client.post("/api/launcher/panel/cases", json={"cases": custom}, headers=headers)
    assert saved.status_code == 200

    current = client.get("/api/launcher/panel/cases", headers=headers).json()
    assert [c["id"] for c in current["cases"]] == ["my-case"]
    # Игрок видит уже новые кейсы.
    _register_offline(client, "CaseAdmin", "launcher-uuid-0800")
    economy = client.get("/api/launcher/economy/cases", headers={"x-offline-nick": "CaseAdmin"}).json()
    assert [c["id"] for c in economy["cases"]] == ["my-case"]

    # Невалидные кейсы отклоняются.
    for bad in ([], [{"id": "x", "title": "Нет призов", "prizes": []}],
                [{"id": "dup", "title": "A", "prizes": [{"kind": "coins", "amount": 1}]},
                 {"id": "dup", "title": "B", "prizes": [{"kind": "coins", "amount": 1}]}],
                [{"id": "zero", "title": "Ноль", "prizes": [{"kind": "coins", "amount": 0}]}]):
        assert client.post("/api/launcher/panel/cases", json={"cases": bad},
                           headers=headers).status_code == 400


# ---------------------------------------------------------------------------
# Косметика: каталог, загрузка картинки, покупка
# ---------------------------------------------------------------------------

# Маленький валидный PNG (заголовок + мусор) — нам важна проверка сигнатуры.
TEST_PNG_BASE64 = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 24).decode()


def test_cosmetics_admin_crud_and_buy(client: TestClient, db, admin_token: str) -> None:
    headers = {"authorization": f"Bearer {admin_token}"}
    created = client.post(
        "/api/launcher/panel/cosmetics",
        json={"id": "phoenix", "kind": "avatar", "title": "Феникс", "price": 100,
              "rarity": "epic", "image": TEST_PNG_BASE64},
        headers=headers,
    )
    assert created.status_code == 200
    item = created.json()["item"]
    assert item["itemKey"] == "avatar:phoenix"
    assert item["imageUrl"].endswith("/cosmetics/phoenix.png")
    # Картинка реально легла в каталог.
    assert os.path.isfile(os.path.join(admin_panel.COSMETICS_DIR, "phoenix.png"))

    listing = client.get("/api/launcher/panel/cosmetics", headers=headers).json()
    assert [i["id"] for i in listing["items"]] == ["phoenix"]

    # Не-PNG и мусор отклоняются.
    assert client.post("/api/launcher/panel/cosmetics",
                       json={"id": "bad1", "kind": "frame", "title": "X", "image": "not-base64!!"},
                       headers=headers).status_code in (400, 422)
    junk = base64.b64encode(b"GIF89a!!!!").decode()
    assert client.post("/api/launcher/panel/cosmetics",
                       json={"id": "bad2", "kind": "frame", "title": "X", "image": junk},
                       headers=headers).status_code == 400

    # Игрок: каталог, нехватка монет, покупка, повторная покупка.
    player = _register_offline(client, "Buyer", "launcher-uuid-0900")
    ely_id = player["elyId"]
    nick = {"x-offline-nick": "Buyer"}
    catalog = client.get("/api/launcher/economy/cosmetics", headers=nick).json()
    assert catalog["items"][0]["owned"] is False

    too_poor = client.post("/api/launcher/economy/buy", json={"itemKey": "avatar:phoenix"},
                           headers=nick)
    assert too_poor.status_code == 400

    client.post(f"/api/launcher/panel/players/{ely_id}/balance",
                json={"delta": 150, "reason": "На аватарку"}, headers=headers)
    bought = client.post("/api/launcher/economy/buy", json={"itemKey": "avatar:phoenix"},
                         headers=nick)
    assert bought.status_code == 200
    assert bought.json()["coins"] == 50

    again = client.post("/api/launcher/economy/buy", json={"itemKey": "avatar:phoenix"},
                        headers=nick)
    assert again.status_code == 409

    catalog = client.get("/api/launcher/economy/cosmetics", headers=nick).json()
    assert catalog["items"][0]["owned"] is True
    card = client.get(f"/api/launcher/panel/players/{ely_id}", headers=headers).json()
    assert any(entry["itemKey"] == "avatar:phoenix" for entry in card["inventory"])

    #Ban блокирует покупку; удаление предмета закрывает его в каталоге.
    client.post(f"/api/launcher/panel/players/{ely_id}/ban",
                json={"banned": True, "reason": "Тест"}, headers=headers)
    assert client.post("/api/launcher/economy/buy", json={"itemKey": "avatar:phoenix"},
                       headers=nick).status_code == 403
    client.post(f"/api/launcher/panel/players/{ely_id}/ban",
                json={"banned": False}, headers=headers)

    removed = client.delete("/api/launcher/panel/cosmetics/phoenix", headers=headers)
    assert removed.status_code == 200
    assert client.post("/api/launcher/economy/buy", json={"itemKey": "avatar:phoenix"},
                       headers=nick).status_code == 404


def test_cosmetics_endpoints_require_token(client: TestClient, db) -> None:
    assert client.get("/api/launcher/panel/cosmetics").status_code in (401, 503)
    assert client.get("/api/launcher/panel/cases").status_code in (401, 503)
    assert client.post("/api/launcher/panel/2fa/enroll", json={"password": "x"}).status_code in (401, 429)


def test_admin_ui_is_served(client: TestClient, db) -> None:
    # Веб-панель отдаётся по обоим адресам (IP и домен — один и тот же backend).
    for path in ("/api/launcher/panel", "/api/launcher/panel/ui"):
        res = client.get(path)
        assert res.status_code == 200, path
        assert res.headers["content-type"].startswith("text/html")
        assert "FenixCraft" in res.text
        assert "/panel/login" in res.text


# ---------------------------------------------------------------------------
# Обращения игроков: тикет из лаунчера → панель → ответ игроку
# ---------------------------------------------------------------------------


def test_feedback_ticket_roundtrip(client: TestClient, db, admin_token: str) -> None:
    headers = {"authorization": f"Bearer {admin_token}"}
    _register_offline(client, "TicketNick", "launcher-uuid-1000")
    nick = {"x-offline-nick": "TicketNick"}

    # Игрок отправляет тикет из лаунчера (с launcherId установки).
    sent = client.post(
        "/api/launcher/feedback",
        json={"kind": "bug", "text": "Не запускается игра", "launcherId": "launcher-uuid-1000"},
        headers=nick,
    )
    assert sent.status_code == 200

    # В панели тикет виден с ником и launcher-ID.
    listing = client.get("/api/launcher/panel/feedback", headers=headers).json()
    assert len(listing["feedback"]) == 1
    ticket = listing["feedback"][0]
    assert ticket["username"] == "TicketNick"
    assert ticket["launcher_id"] == "launcher-uuid-1000"
    assert ticket["kind"] == "bug"
    assert ticket["done"] == 0 and ticket["reply"] == ""

    # Админ отвечает — ответ доходит до игрока (/economy/feedback/mine).
    replied = client.post(f"/api/launcher/panel/feedback/{ticket['id']}",
                          json={"reply": "Скоро починим"}, headers=headers)
    assert replied.status_code == 200
    mine = client.get("/api/launcher/economy/feedback/mine", headers=nick).json()
    assert mine["feedback"][0]["reply"] == "Скоро починим"


def test_feedback_threads_same_launcher_ticket(client: TestClient, db, admin_token: str) -> None:
    # Сообщения от одного launcher-id склеиваются в один открытый тикет,
    # ответ игрока (ticketId) приходит в тот же тикет, после закрытия — новый.
    nick = {"x-offline-nick": "ThreadNick"}
    for msg in ("Первое сообщение", "Второе сообщение"):
        sent = client.post(
            "/api/launcher/feedback",
            json={"kind": "bug", "text": msg, "launcherId": "uuid-thread-1"},
            headers=nick,
        )
        assert sent.status_code == 200
    headers = {"authorization": f"Bearer {admin_token}"}
    listing = client.get("/api/launcher/panel/feedback", headers=headers).json()
    tickets = [f for f in listing["feedback"] if f["launcher_id"] == "uuid-thread-1"]
    assert len(tickets) == 1
    assert "Первое сообщение" in tickets[0]["text"]
    assert "Второе сообщение" in tickets[0]["text"]

    replied = client.post(
        "/api/launcher/feedback",
        json={"kind": "вопрос", "text": "Ответ игрока", "ticketId": tickets[0]["id"]},
        headers=nick,
    )
    assert replied.status_code == 200
    listing = client.get("/api/launcher/panel/feedback", headers=headers).json()
    ticket = next(f for f in listing["feedback"] if f["id"] == tickets[0]["id"])
    assert "Ответ игрока" in ticket["text"]

    client.post(f"/api/launcher/panel/feedback/{ticket['id']}",
                json={"done": True}, headers=headers)
    client.post(
        "/api/launcher/feedback",
        json={"kind": "bug", "text": "Третье сообщение", "launcherId": "uuid-thread-1"},
        headers=nick,
    )
    listing = client.get("/api/launcher/panel/feedback", headers=headers).json()
    assert len([f for f in listing["feedback"] if f["launcher_id"] == "uuid-thread-1"]) == 2


def test_feedback_rejects_bad_launcher_id(client: TestClient, db) -> None:
    # Невалидный launcherId не ломает тикет — просто не сохраняется.
    sent = client.post(
        "/api/launcher/feedback",
        json={"text": "Пропал скин", "launcherId": "<script>x"},
        headers={"x-offline-nick": "AnonNick"},
    )
    assert sent.status_code == 200
    # Слишком короткий текст отклоняется моделью.
    assert client.post("/api/launcher/feedback",
                       json={"text": "я"}, headers={"x-offline-nick": "AnonNick"}).status_code == 422


# ---------------------------------------------------------------------------
# Ивенты: CRUD админки, карточки для лаунчера, участие, призы, мост наград
# ---------------------------------------------------------------------------


def _tiny_png() -> bytes:
    """Миниатюрный PNG: достаточно магии байтов для проверки загрузки."""
    return b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


def _create_event(client: TestClient, admin_token: str, **over) -> int:
    payload = {
        "title": "Зимний ивент",
        "subtitle": "Мастерская феникса",
        "text": "Собери подарки в снежной мастерской.",
        "prizeCoins": 500,
        "prizeItem": "minecraft:diamond",
        "prizeQty": 2,
    }
    payload.update(over)
    response = client.post(
        "/api/launcher/admin/events", json=payload,
        headers={"authorization": f"Bearer {admin_token}"},
    )
    assert response.status_code == 200
    return response.json()["id"]


def test_event_crud_and_public_list(client: TestClient, db, admin_token: str) -> None:
    headers = {"authorization": f"Bearer {admin_token}"}
    assert client.get("/api/launcher/events").json()["events"] == []

    event_id = _create_event(client, admin_token)
    listing = client.get("/api/launcher/admin/events", headers=headers).json()
    assert [e["id"] for e in listing["events"]] == [event_id]
    assert listing["events"][0]["participants"] == 0

    public = client.get("/api/launcher/events").json()
    assert public["available"] is True
    assert public["events"][0]["title"] == "Зимний ивент"
    assert public["events"][0]["imageUrl"] == ""
    assert public["events"][0]["joined"] is False

    # Неактивный ивент не виден публично.
    client.post(
        "/api/launcher/admin/events",
        json={"id": event_id, "title": "Зимний ивент", "active": False},
        headers=headers,
    )
    assert client.get("/api/launcher/events").json()["events"] == []


def test_event_image_upload_and_serve(client: TestClient, db, admin_token: str) -> None:
    headers = {"authorization": f"Bearer {admin_token}"}
    event_id = _create_event(client, admin_token, prizeItem="")
    raw = _tiny_png()
    uploaded = client.post(
        f"/api/launcher/admin/events/{event_id}/image",
        json={"data": "data:image/png;base64," + base64.b64encode(raw).decode()},
        headers=headers,
    )
    assert uploaded.status_code == 200
    assert uploaded.json()["imageUrl"].endswith(f"/events/{event_id}/image")

    served = client.get(f"/api/launcher/events/{event_id}/image")
    assert served.status_code == 200
    assert served.content.startswith(b"\x89PNG")
    assert client.get("/api/launcher/events").json()["events"][0]["imageUrl"] != ""

    # Мусор в base64 отклоняется (длина проходит min_length, но decode падает).
    bad = client.post(
        f"/api/launcher/admin/events/{event_id}/image",
        json={"data": "это точно не base64!!! и длиннее 16 символов"},
        headers=headers,
    )
    assert bad.status_code == 400


def test_event_join_leave_and_prize(client: TestClient, db, admin_token: str) -> None:
    headers = {"authorization": f"Bearer {admin_token}"}
    nick = {"x-offline-nick": "EventPlayer"}
    player = _register_offline(client, "EventPlayer", "launcher-uuid-0200")
    event_id = _create_event(client, admin_token, prizeCoins=500)

    joined = client.post(f"/api/launcher/events/{event_id}/join", headers=nick)
    assert joined.status_code == 200
    assert joined.json()["joined"] is True
    public = client.get("/api/launcher/events", headers=nick).json()["events"][0]
    assert public["joined"] is True
    assert public["participants"] == 1

    participants = client.get(
        f"/api/launcher/admin/events/{event_id}/participants", headers=headers
    ).json()["participants"]
    assert participants[0]["elyId"] == player["elyId"]
    assert participants[0]["joined"] is True
    assert participants[0]["granted"] is False

    # Приз: монеты начисляются, повторная выдача отклоняется.
    before = client.get("/api/launcher/economy/me", headers=nick).json()["coins"]
    granted = client.post(
        f"/api/launcher/admin/events/{event_id}/prize",
        json={"elyId": player["elyId"]},
        headers=headers,
    )
    assert granted.status_code == 200
    assert granted.json()["coins"] == 500
    after = client.get("/api/launcher/economy/me", headers=nick).json()["coins"]
    assert after == before + 500
    again = client.post(
        f"/api/launcher/admin/events/{event_id}/prize",
        json={"elyId": player["elyId"]},
        headers=headers,
    )
    assert again.status_code == 409

    # Leave не стирает историю: приз остаётся выданным.
    left = client.post(f"/api/launcher/events/{event_id}/leave", headers=nick)
    assert left.status_code == 200
    wins = client.get("/api/launcher/events/wins", headers=nick).json()["wins"]
    assert wins[0]["title"] == "Зимний ивент"
    assert wins[0]["coins"] == 500


def test_event_prize_requires_participation(client: TestClient, db, admin_token: str) -> None:
    headers = {"authorization": f"Bearer {admin_token}"}
    player = _register_offline(client, "NoJoinNick", "launcher-uuid-0201")
    event_id = _create_event(client, admin_token, prizeCoins=100)
    missing = client.post(
        f"/api/launcher/admin/events/{event_id}/prize",
        json={"elyId": player["elyId"]},
        headers=headers,
    )
    assert missing.status_code == 404


def test_event_bridge_pending_and_done(client: TestClient, db, admin_token: str,
                                       monkeypatch: pytest.MonkeyPatch) -> None:
    headers = {"authorization": f"Bearer {admin_token}"}
    nick = {"x-offline-nick": "BridgePlayer"}
    player = _register_offline(client, "BridgePlayer", "launcher-uuid-0202")
    event_id = _create_event(client, admin_token, prizeCoins=0, prizeItem="minecraft:golden_apple")

    # Токен моста не настроен — очередь закрыта (503).
    monkeypatch.setattr(admin_panel, "EVENTS_BRIDGE_TOKEN", "")
    assert client.get("/api/launcher/events/pending-items").status_code == 503

    monkeypatch.setattr(admin_panel, "EVENTS_BRIDGE_TOKEN", "bridge-secret")

    client.post(f"/api/launcher/events/{event_id}/join", headers=nick)
    client.post(
        f"/api/launcher/admin/events/{event_id}/prize",
        json={"elyId": player["elyId"]},
        headers=headers,
    )

    # Токен настроен, но не передан или неверен.
    assert client.get("/api/launcher/events/pending-items").status_code == 403
    assert client.get("/api/launcher/events/pending-items?token=wrong").status_code == 403

    pending = client.get("/api/launcher/events/pending-items?token=bridge-secret").json()["items"]
    assert pending == [{
        "eventId": event_id,
        "elyId": player["elyId"],
        "username": "BridgePlayer",
        "item": "minecraft:golden_apple",
        "qty": 2,
    }]

    done = client.post("/api/launcher/events/items-done", json={
        "token": "bridge-secret",
        "items": [{"eventId": event_id, "elyId": player["elyId"]}],
    })
    assert done.status_code == 200
    assert done.json()["done"] == 1
    assert client.get("/api/launcher/events/pending-items?token=bridge-secret").json()["items"] == []


def test_event_delete_removes_row_and_image(client: TestClient, db, admin_token: str) -> None:
    headers = {"authorization": f"Bearer {admin_token}"}
    event_id = _create_event(client, admin_token)
    client.post(
        f"/api/launcher/admin/events/{event_id}/image",
        json={"data": base64.b64encode(_tiny_png()).decode()},
        headers=headers,
    )
    deleted = client.delete(f"/api/launcher/admin/events/{event_id}", headers=headers)
    assert deleted.status_code == 200
    assert client.get("/api/launcher/admin/events", headers=headers).json()["events"] == []
    assert client.get(f"/api/launcher/events/{event_id}/image").status_code == 404
    # Файл картинки удалён вместе с ивентом.
    assert os.listdir(admin_panel.EVENTS_DIR) == []