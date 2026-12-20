import contextlib

import pytest
from fastapi.testclient import TestClient

import app as backend
import theme_editor


@pytest.fixture
def client() -> TestClient:
    return TestClient(backend.app)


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
