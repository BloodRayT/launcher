import hashlib

import pytest
from fastapi.testclient import TestClient

import app as backend
import security

PROFILE = "1.21.1-neoforge"
OPTIONS_PATH = f"/files/{PROFILE}/options.txt"


@pytest.fixture
def client() -> TestClient:
    security.reset_rate_limit()
    return TestClient(backend.app, client=("127.0.0.1", 50000))


def test_servers_are_served_from_the_committed_file(client: TestClient) -> None:
    response = client.get("/api/launcher/servers")

    assert response.status_code == 200
    assert {server["id"] for server in response.json()} == {"fenix-main", "fenix-mods"}


def test_servers_fall_back_when_the_file_path_is_a_directory(
    client: TestClient, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Docker создаёт папку на месте несуществующего файла из volume.
    monkeypatch.setattr(backend, "SERVERS_FILE", str(tmp_path))

    response = client.get("/api/launcher/servers")

    assert response.status_code == 200
    assert len(response.json()) == 2


def test_manifest_lists_files_with_correct_hashes(client: TestClient) -> None:
    response = client.get(f"/api/launcher/manifest/{PROFILE}")

    assert response.status_code == 200
    manifest = response.json()
    assert manifest["profile"] == PROFILE
    options = next(item for item in manifest["files"] if item["path"] == "options.txt")
    served = client.get(OPTIONS_PATH).content
    assert options["sha256"] == hashlib.sha256(served).hexdigest()
    assert options["size"] == len(served)


def test_every_manifest_url_is_downloadable(client: TestClient) -> None:
    manifest = client.get(f"/api/launcher/manifest/{PROFILE}").json()

    assert manifest["files"]
    for item in manifest["files"]:
        path = item["url"].removeprefix("http://fenixcraft.ru")
        assert client.get(path).status_code == 200, path


def test_neoforge_26_2_profile_lists_its_mods(
    client: TestClient, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile = "26.2-iris-neoforge"
    mod = tmp_path / profile / "mods" / "iris-neoforge-1.11.4+mc26.2.jar"
    mod.parent.mkdir(parents=True)
    mod.write_bytes(b"jar")
    monkeypatch.setattr(backend, "STORAGE_DIR", str(tmp_path))

    manifest = client.get(f"/api/launcher/manifest/{profile}").json()

    assert manifest["profile"] == profile
    assert [item["path"] for item in manifest["files"]] == ["mods/iris-neoforge-1.11.4+mc26.2.jar"]
    assert manifest["files"][0]["sha256"] == hashlib.sha256(b"jar").hexdigest()


def test_unknown_profile_is_not_found(client: TestClient) -> None:
    assert client.get("/api/launcher/manifest/latest-vanilla").status_code == 404


@pytest.mark.parametrize("profile", ["%2e%2e", "..", ".hidden", "%2e%2e%5capp"])
def test_profile_cannot_escape_the_storage_folder(client: TestClient, profile: str) -> None:
    response = client.get(f"/api/launcher/manifest/{profile}")

    assert response.status_code == 404
    assert "app.py" not in response.text
