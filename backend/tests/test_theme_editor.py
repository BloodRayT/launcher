import contextlib
import hashlib
import json
import os

import pytest
from fastapi.testclient import TestClient

import app as backend
import security
import theme_editor


@pytest.fixture
def client() -> TestClient:
    security.reset_rate_limit()
    # Клиент за доверенным loopback-прокси: так X-Forwarded-For учитывается как в проде.
    return TestClient(backend.app, client=("127.0.0.1", 50000))


@pytest.fixture
def password_file(tmp_path, monkeypatch: pytest.MonkeyPatch) -> str:
    path = tmp_path / "theme_editor_password.txt"
    path.write_text("# комментарий\n\n  Secret-123  \n", encoding="utf-8")
    monkeypatch.setattr(theme_editor, "PASSWORD_FILE", str(path))
    theme_editor._attempts.clear()
    return str(path)


def _login(client: TestClient, password: str):
    return client.post("/api/launcher/admin/login", json={"password": password})


def test_login_is_disabled_without_password(client: TestClient, tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    empty = tmp_path / "empty.txt"
    empty.write_text("# только комментарий\n", encoding="utf-8")
    monkeypatch.setattr(theme_editor, "PASSWORD_FILE", str(empty))
    theme_editor._attempts.clear()

    response = _login(client, "anything")

    assert response.status_code == 503
    assert "не задан" in response.json()["detail"]


def test_login_rejects_wrong_password_and_issues_token_for_right_one(
    client: TestClient, password_file: str
) -> None:
    assert _login(client, "wrong").status_code == 401

    response = _login(client, "Secret-123")

    assert response.status_code == 200
    body = response.json()
    assert body["token"]
    assert body["expiresAt"] > 0
    assert theme_editor._token_valid(body["token"], "Secret-123")
    assert not theme_editor._token_valid(body["token"] + "x", "Secret-123")


def test_changing_password_invalidates_old_tokens(client: TestClient, password_file: str) -> None:
    token = _login(client, "Secret-123").json()["token"]
    assert theme_editor._token_valid(token, "Secret-123")

    with open(password_file, "w", encoding="utf-8") as handle:
        handle.write("New-Secret-456\n")

    assert not theme_editor._token_valid(token, "New-Secret-456")
    assert _login(client, "Secret-123").status_code == 401
    assert _login(client, "New-Secret-456").status_code == 200


def test_login_rate_limits_attempts_per_address(
    client: TestClient, password_file: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(theme_editor, "LOGIN_LIMIT", 2)
    theme_editor._attempts.clear()
    headers = {"x-forwarded-for": "203.0.113.7"}

    for _ in range(2):
        response = client.post("/api/launcher/admin/login", json={"password": "wrong"}, headers=headers)
        assert response.status_code == 401

    blocked = client.post("/api/launcher/admin/login", json={"password": "wrong"}, headers=headers)
    assert blocked.status_code == 429
    # Другой IP не заблокирован.
    other = client.post(
        "/api/launcher/admin/login", json={"password": "Secret-123"}, headers={"x-forwarded-for": "203.0.113.8"}
    )
    assert other.status_code == 200


def test_publish_requires_valid_token_and_valid_themes(client: TestClient, password_file: str, monkeypatch) -> None:
    monkeypatch.setattr(theme_editor, "GITHUB_TOKEN", "gh-test")
    theme = {"id": "theme-ok", "name": "Ок", "base": "lava", "elements": []}

    assert client.post("/api/launcher/admin/publish", json={"token": "bad", "themes": [theme]}).status_code == 401

    token = _login(client, "Secret-123").json()["token"]
    for bad in [
        [],
        [{**theme, "base": "emerald"}],
        [{**theme, "id": "emerald"}],
        [{**theme, "id": "../evil"}],
    ]:
        response = client.post("/api/launcher/admin/publish", json={"token": token, "themes": bad})
        assert response.status_code == 400, bad
    non_object = client.post("/api/launcher/admin/publish", json={"token": token, "themes": [theme, "not-an-object"]})
    assert non_object.status_code in (400, 422)


def test_publish_commits_themes_to_github(client: TestClient, password_file: str, monkeypatch) -> None:
    monkeypatch.setattr(theme_editor, "GITHUB_TOKEN", "gh-test")
    monkeypatch.setattr(theme_editor, "GITHUB_REPO", "BloodRayT/launcher")
    monkeypatch.setattr(theme_editor, "GITHUB_BRANCH", "main")
    calls = []

    def fake_put(client_obj, repo, branch, path, content, message):
        calls.append((repo, branch, path, content))

    monkeypatch.setattr(theme_editor, "_github_put_file", fake_put)
    monkeypatch.setattr(theme_editor, "_github_client", lambda token: contextlib.nullcontext())
    token = _login(client, "Secret-123").json()["token"]
    themes = [
        {"id": "theme-one", "name": "Первая", "base": "neonset", "elements": []},
        {"id": "theme-two", "name": "Вторая", "base": "amber", "override": True, "elements": []},
    ]

    response = client.post("/api/launcher/admin/publish", json={"token": token, "themes": themes})

    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    assert body["published"] == ["theme-one", "theme-two"]
    assert [call[2] for call in calls] == ["published-themes/theme-one.json", "published-themes/theme-two.json"]
    assert all(call[0] == "BloodRayT/launcher" and call[1] == "main" for call in calls)
    assert b'"theme-one"' in calls[0][3]


def test_publish_reports_missing_github_token(client: TestClient, password_file: str, monkeypatch) -> None:
    monkeypatch.setattr(theme_editor, "GITHUB_TOKEN", "")
    token = _login(client, "Secret-123").json()["token"]
    theme = {"id": "theme-ok", "name": "Ок", "base": "lava", "elements": []}

    response = client.post("/api/launcher/admin/publish", json={"token": token, "themes": [theme]})

    assert response.status_code == 503


@pytest.fixture
def themes_dir(tmp_path, monkeypatch: pytest.MonkeyPatch) -> str:
    path = tmp_path / "themes"
    monkeypatch.setattr(theme_editor, "THEMES_DIR", str(path))
    return str(path)


def _save(client: TestClient, token: str, themes: list):
    return client.post("/api/launcher/admin/themes", json={"token": token, "themes": themes})


def test_saved_themes_are_listed_and_downloaded(client: TestClient, password_file: str, themes_dir: str) -> None:
    token = _login(client, "Secret-123").json()["token"]
    theme = {"id": "theme-ok", "name": "Ок", "base": "lava", "elements": []}

    response = _save(client, token, [theme])

    assert response.status_code == 200
    assert response.json()["saved"] == ["theme-ok"]
    with open(f"{themes_dir}/theme-ok.json", "rb") as handle:
        data = handle.read()
    index = client.get("/api/launcher/themes").json()["themes"]
    assert [item["id"] for item in index] == ["theme-ok"]
    assert index[0]["sha256"] == hashlib.sha256(data).hexdigest()
    assert index[0]["size"] == len(data)
    download = client.get("/api/launcher/themes/theme-ok")
    assert download.status_code == 200
    assert download.content == data
    assert download.headers["etag"] == index[0]["sha256"]


def test_saving_themes_requires_a_valid_token(client: TestClient, password_file: str, themes_dir: str) -> None:
    theme = {"id": "theme-ok", "name": "Ок", "base": "lava", "elements": []}

    assert _save(client, "bad", [theme]).status_code == 401
    token = _login(client, "Secret-123").json()["token"]
    assert _save(client, token, [{**theme, "base": "emerald"}]).status_code == 400
    assert not os.path.exists(f"{themes_dir}/theme-ok.json")


def test_theme_download_rejects_unknown_and_forbidden_ids(client: TestClient, themes_dir: str) -> None:
    for theme_id in ["emerald", "Bad", "a", "theme-missing"]:
        assert client.get(f"/api/launcher/themes/{theme_id}").status_code == 404


def test_theme_index_skips_broken_and_invalid_files(
    client: TestClient, themes_dir: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    os.makedirs(themes_dir)
    with open(f"{themes_dir}/theme-ok.json", "w", encoding="utf-8") as handle:
        handle.write(json.dumps({"base": "amber", "name": "ok"}))
    with open(f"{themes_dir}/theme-broken.json", "w", encoding="utf-8") as handle:
        handle.write("{not json")
    with open(f"{themes_dir}/theme-emerald.json", "w", encoding="utf-8") as handle:
        handle.write(json.dumps({"base": "emerald"}))
    with open(f"{themes_dir}/Bad Name.json", "w", encoding="utf-8") as handle:
        handle.write("{}")
    with open(f"{themes_dir}/notes.txt", "w", encoding="utf-8") as handle:
        handle.write("hello")
    with open(f"{themes_dir}/theme-big.json", "w", encoding="utf-8") as handle:
        handle.write(json.dumps({"base": "lava", "name": "x" * 100}))
    monkeypatch.setattr(theme_editor, "MAX_THEME_BYTES", 50)

    index = client.get("/api/launcher/themes").json()["themes"]

    assert [item["id"] for item in index] == ["theme-ok"]


def test_deleted_themes_disappear_from_the_server(client: TestClient, password_file: str, themes_dir: str) -> None:
    token = _login(client, "Secret-123").json()["token"]
    theme = {"id": "theme-ok", "name": "Ок", "base": "lava", "elements": []}
    assert _save(client, token, [theme]).status_code == 200

    delete = client.post("/api/launcher/admin/themes/delete", json={"token": token, "id": "theme-ok"})

    assert delete.status_code == 200
    assert client.get("/api/launcher/themes").json()["themes"] == []
    assert client.get("/api/launcher/themes/theme-ok").status_code == 404
    # Повторное удаление не ошибка, а неверный токен и изумруд запрещены.
    assert client.post("/api/launcher/admin/themes/delete", json={"token": token, "id": "theme-ok"}).status_code == 200
    assert client.post("/api/launcher/admin/themes/delete", json={"token": "bad", "id": "theme-ok"}).status_code == 401
    assert client.post("/api/launcher/admin/themes/delete", json={"token": token, "id": "emerald"}).status_code == 400
