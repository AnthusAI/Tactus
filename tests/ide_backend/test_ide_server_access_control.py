import pytest

from tactus.ide import server as ide_server

TOKEN = "test-launch-token"


@pytest.fixture
def launch_workspace(tmp_path, monkeypatch):
    monkeypatch.delenv("TACTUS_IDE_ALLOW_WORKSPACE_ANYWHERE", raising=False)
    workspace = tmp_path / "launch"
    (workspace / "sub").mkdir(parents=True)
    monkeypatch.setattr(ide_server, "WORKSPACE_ROOT", None)
    return workspace


@pytest.fixture
def client(launch_workspace):
    return ide_server.create_app(initial_workspace=str(launch_workspace)).test_client()


@pytest.mark.unauthenticated
def test_api_without_token_is_refused(client):
    assert client.get("/api/workspace").status_code == 401
    assert client.post("/api/workspace", json={"root": "/"}).status_code == 401
    assert client.get("/api/hitl/stream").status_code == 401
    assert client.get("/api/run/stream?path=x").status_code == 401


@pytest.mark.unauthenticated
def test_wrong_token_is_refused(client):
    response = client.get("/api/workspace", headers={"Authorization": "Bearer nope"})
    assert response.status_code == 401


@pytest.mark.unauthenticated
def test_health_stays_open(client):
    assert client.get("/health").status_code == 200


@pytest.mark.unauthenticated
@pytest.mark.parametrize(
    "headers,query",
    [
        ({"Authorization": f"Bearer {TOKEN}"}, ""),
        ({"X-Tactus-IDE-Token": TOKEN}, ""),
        ({}, f"?token={TOKEN}"),
    ],
)
def test_correct_token_is_accepted(client, headers, query):
    assert client.get(f"/api/workspace{query}", headers=headers).status_code == 200


@pytest.mark.unauthenticated
def test_cookie_token_is_accepted(client):
    client.set_cookie("tactus_ide_token", TOKEN)
    assert client.get("/api/workspace").status_code == 200


@pytest.mark.unauthenticated
def test_generated_token_when_none_supplied(monkeypatch, launch_workspace):
    monkeypatch.delenv("TACTUS_IDE_TOKEN", raising=False)
    app = ide_server.create_app(initial_workspace=str(launch_workspace))
    generated = app.config["TACTUS_IDE_TOKEN"]
    assert len(generated) >= 32
    assert app.test_client().get("/api/workspace").status_code == 401
    ok = app.test_client().get("/api/workspace", headers={"X-Tactus-IDE-Token": generated})
    assert ok.status_code == 200


def test_cross_site_fetch_metadata_is_refused(client):
    response = client.get("/api/run/stream?path=x", headers={"Sec-Fetch-Site": "cross-site"})
    assert response.status_code == 403
    same_origin = client.get("/api/workspace", headers={"Sec-Fetch-Site": "same-origin"})
    assert same_origin.status_code == 200


def test_workspace_cannot_leave_launch_workspace(client, launch_workspace):
    refused = client.post("/api/workspace", json={"root": "/"})
    assert refused.status_code == 403
    sibling = client.post("/api/workspace", json={"root": str(launch_workspace.parent)})
    assert sibling.status_code == 403
    traversal = client.post("/api/workspace", json={"root": str(launch_workspace / "sub" / "..")})
    assert traversal.status_code == 200
    allowed = client.post("/api/workspace", json={"root": str(launch_workspace / "sub")})
    assert allowed.status_code == 200


def test_operator_can_unpin_workspace(client, launch_workspace, monkeypatch):
    monkeypatch.setenv("TACTUS_IDE_ALLOW_WORKSPACE_ANYWHERE", "1")
    response = client.post("/api/workspace", json={"root": str(launch_workspace.parent)})
    assert response.status_code == 200


@pytest.mark.parametrize(
    "path",
    [
        "/api/traces/runs?procedure=../../etc/passwd",
        "/api/traces/runs/abc?procedure=../x",
        "/api/traces/runs/abc/checkpoints?procedure=..%2Fx",
        "/api/traces/runs/abc/checkpoints/1?procedure=../x",
        "/api/traces/runs/abc/statistics?procedure=../x",
        "/api/traces/runs/..%2Fx/events",
    ],
)
def test_storage_identifier_traversal_is_refused(client, path):
    assert client.get(path).status_code in (400, 404)
    assert client.get(path).status_code != 200


def test_traversal_in_query_is_a_bad_request(client):
    assert client.get("/api/traces/runs?procedure=../x").status_code == 400
    assert client.delete("/api/procedures/..%2Fx/checkpoints").status_code in (400, 404)


def test_index_requires_launch_token(tmp_path, launch_workspace):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html>ide</html>")
    app = ide_server.create_app(
        initial_workspace=str(launch_workspace), frontend_dist_dir=str(dist)
    )
    page_client = app.test_client()
    assert page_client.get("/").status_code == 401
    launched = page_client.get(f"/?token={TOKEN}")
    assert launched.status_code == 302
    assert "HttpOnly" in launched.headers["Set-Cookie"]
    assert "SameSite=Strict" in launched.headers["Set-Cookie"]
    assert page_client.get("/").status_code == 200
