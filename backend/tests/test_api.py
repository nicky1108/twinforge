import secrets
import time

from fastapi.testclient import TestClient
from twinforge.api import create_app
from twinforge.config import Settings, sample_graph


def test_api_static_and_stream(client):
    assert client.get("/").status_code == 200
    assert "/assets/" in client.get("/").text
    assert client.get("/api/health").json()["graph"]["entities"] >= 10
    assert len(client.get("/api/agents").json()["items"]) == 10
    assert len(client.post("/api/agents/probe").json()["items"]) == 10
    assert client.get("/api/context/search", params={"q": "小林"}).json()["items"][0]["name"] == "小林"
    assert client.get("/api/context/neighbors", params={"id": "people/lin"}).json()["items"]
    assembled = client.get("/api/context/assemble", params={"max_tokens": 50, "q": "星桥"}).json()
    assert 0 < assembled["tokens"] <= 50
    assert client.post("/api/context/rebuild").json()["relationships"] >= 11
    with client.websocket_connect("/ws/events") as socket:
        assert socket.receive_json()["type"] == "connected"
        body = {"text": "请介绍一下星桥", "silence_sec": 2, "event_id": "synthetic-id"}
        result = client.post("/api/simulator/inbound", json=body).json()
        first = socket.receive_json()
        assert first["type"] == "events" and "synthetic-id" not in str(first)
        assert client.post("/api/simulator/inbound", json=body).json()["status"] == "duplicate"
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            audit = client.get("/api/audit").json()
            if audit["outbound"] and audit["outbound"][0]["delivery_status"] == "SENT":
                break
            time.sleep(0.05)
        assert len(audit["outbound"]) == 1
        assert audit["decisions"][0]["trace_id"] == result["trace_id"]
        assert client.get("/api/simulator/history").json()["items"][-1]["role"] == "assistant"
        rating = {"outbound_id": audit["outbound"][0]["id"], "rating": "thumbs_up"}
        assert client.post("/api/feedback", json=rating).json()["rating"] == "thumbs_up"
        assert client.get("/api/health").json()["counts"]["feedback"] == 1


def test_isolation_and_routes(client, tmp_path):
    vault = tmp_path / "isolated"
    vault.mkdir()
    assert (
        client.post(
            "/api/workspaces",
            json={"workspace_id": "other", "display_name": "演示", "vault_path": str(vault)},
        ).status_code
        == 201
    )
    assert client.get("/api/context/graph?workspace=other").json()["entities"] == []
    assert client.get("/api/health?workspace=missing").status_code == 404
    assert client.post("/api/simulator/inbound?workspace=other", json={"text": "x"}).status_code == 200
    client.post("/api/simulator/read?workspace=other", json={})
    assert client.get("/api/health").json()["counts"]["events"] == 0
    assert client.get("/api/health?workspace=other").json()["counts"]["events"] == 2
    routing = {
        "primary": "agy",
        "fallback": "mock",
        "profiles": {"agy": {"model": "example", "effort": "high"}},
    }
    assert client.put("/api/agents", json=routing).json()["routing"]["primary"] == "agy"
    assert Settings().load().agents.profiles["agy"].effort == "high"
    assert client.get("/api/agents?workspace=other").json()["routing"]["primary"] == "mock"
    assert client.get("/api/health", headers={"origin": "https://example.org"}).status_code == 403
    assert client.get("/api/health", headers={"host": "example.org"}).status_code == 400


def test_mounted_knowledge(client):
    path = "/api/knowledge/sources"
    data = client.post(path, json={"path": str(sample_graph())}).json()
    assert data["changed"] > 0
    assert len(client.get(path).json()["adapters"]) == 4
    url = path + "/" + data["id"]
    assert client.post(url + "/sync").json()["changed"] == 0
    assert not client.get("/api/knowledge/search?q=星桥&zone=external").json()["items"]
    assert client.patch(url + "?scope=external_safe").status_code == 200
    assert client.get("/api/knowledge/search?q=星桥&zone=external").json()["items"]
    assert client.delete(url).status_code == 200
    assert not client.get("/api/knowledge/search?q=星桥").json()["items"]


def test_registry_crud_and_secrets(client, monkeypatch):
    url = "/api/registry"
    secret = secrets.token_urlsafe()
    monkeypatch.setenv("AUTH_SOURCE", secret)
    item = {"id": "srv", "kind": "mcp", "command": "server", "env_refs": {"KEY": secret}}
    res = client.post(url, json=item)
    assert res.status_code == 422 and secret not in res.text
    item["env_refs"]["KEY"] = "${AUTH_SOURCE}"
    assert client.post(url, json=item).status_code == 201
    assert secret not in client.get(url).text
    path = url + "/workspace/srv"
    assert client.get(path).json()["enabled"]
    assert client.put(path, json={**item, "command": "updated"}).status_code == 200
    target = url + "/projection?target=codex"
    assert "updated" in client.get(target).text and secret not in client.get(target).text
    assert client.patch(path, json={"enabled": False}).status_code == 200
    assert "updated" not in client.get(target).text
    assert client.delete(path).status_code == 200


def test_challenge_and_denial(monkeypatch):
    s = Settings()
    ws = s.load()
    ws.feishu.enabled = True
    s.save(ws)
    secret = secrets.token_hex()
    monkeypatch.setenv("FEISHU_VERIFICATION_TOKEN", secret)
    with TestClient(create_app()) as client:
        assert secret not in client.get("/api/connectors").text
        payload = {"type": "url_verification", "challenge": "ok", "token": secret}
        assert client.post("/api/webhooks/feishu", json=payload).json() == {"challenge": "ok"}
        assert client.post("/api/webhooks/feishu", json={}).status_code == 403
        assert client.post("/api/webhooks/dingtalk", json={}).status_code == 403
        assert client.get("/api/events").json() == []


def test_daemon_singleton():
    import pytest
    from twinforge.cli import daemon_lock, live_status

    settings = Settings()
    assert live_status(settings, "default") is None
    with daemon_lock(settings, "127.0.0.1", 18787):
        assert (settings.home / "daemon.json").is_file()
        with pytest.raises(SystemExit), daemon_lock(settings, "127.0.0.1", 18788):
            pass
    assert not (settings.home / "daemon.json").exists()
