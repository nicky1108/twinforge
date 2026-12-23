"""MA credentials stay private across link, discovery, restart and hosted requests."""

import json
import logging
import secrets
import sys

import httpx
import pytest
from fastapi.testclient import TestClient
from ma_openapi_stub import MAStub
from pydantic import SecretStr
from twinforge.agents.ma_openapi import MA_ID, MAOpenAPIClient, resolve_ma_token, verify_ma_connection
from twinforge.agents.ma_tokens import MATokenStore
from twinforge.api import create_app
from twinforge.cli import main
from twinforge.config import MA_TOKEN_ENV, AgentLinkInput, Settings
from twinforge.privacy import PRIVATE_CONFIG_FILES
from twinforge.storage import HostingError

MA = f"/api/agents/{MA_ID}"


@pytest.fixture
def server(monkeypatch):
    with MAStub() as stub:
        transport = httpx.MockTransport(stub.in_memory)
        monkeypatch.setattr(
            httpx.AsyncHTTPTransport, "handle_async_request", transport.handle_async_request
        )
        yield stub


def check_status(data, source):
    assert data["token_source"] == source
    assert data["token_configured"] is (source != "none")
    if data.get("link_config"):
        check_status(data["link_config"], source)


def check_private(home, caplog, *values):
    for value in values:
        assert value not in caplog.text
        for path in home.rglob("*"):
            if path.is_file():
                assert value.encode() not in path.read_bytes(), path.name


def test_verify_is_temporary_including_models_and_errors(client, server, caplog):
    caplog.set_level(logging.DEBUG)
    runtime = client.app.state.runtimes["default"]
    body = server.link | {"ma_token": server.token}
    link = AgentLinkInput(**body)
    assert isinstance(link.ma_token, SecretStr)
    assert "ma_token" not in repr(link) and "ma_token" not in link.model_dump()
    assert server.token not in repr(link) + link.model_dump_json()
    server.modes[0]["description"] = server.token
    server.modes.append({"mode": server.token})
    response = client.post(MA + "/verify", json=body | {"remote_agent_id": None})
    assert response.is_success and server.token not in response.text
    check_status(response.json(), "none")
    assert response.json()["handshake"]["available_agents"][0]["id"] == server.agent
    assert response.json()["model_catalog"]["available_models"][0]["id"] == "performance"
    assert server.matching("/session-modes")
    server.detail = 403
    for path in ("/verify", "/link"):
        failure = client.post(MA + path, json=body)
        assert failure.status_code == 400 and server.token not in failure.text
        check_status(failure.json(), "none")
    assert MA_ID not in runtime.hosting._model_catalog_cache
    assert not runtime.hosting.ma_tokens.path.exists()
    assert not (runtime.settings.home / "mcp_secrets.key").exists()
    assert not client.get(MA).json()["linked"]
    check_private(runtime.settings.home, caplog, server.token)


def test_local_priority_cli_restart_and_clear(server, monkeypatch, caplog, capsys):
    caplog.set_level(logging.DEBUG)
    home = Settings().home
    fallback = secrets.token_hex()
    monkeypatch.setenv("MA_TEST_TOKEN", fallback)
    local = server.token
    with TestClient(create_app()) as client:
        result = client.post(MA + "/link", json=server.link | {"ma_token": local})
        assert result.is_success and local not in result.text and fallback not in result.text
        check_status(result.json()["agent"], "local_encrypted")
        check_status(result.json()["handshake"], "local_encrypted")
        assert result.json()["model_catalog"]["model_list_status"] == "ok"
        store = client.app.state.runtimes["default"].hosting.ma_tokens
        assert store.read().token.get_secret_value() == local
        assert store.path.name in PRIVATE_CONFIG_FILES
        assert store.path.stat().st_mode & 0o777 == 0o600
        assert (home / "mcp_secrets.key").stat().st_mode & 0o777 == 0o600
        before = store.path.read_bytes()
        assert client.put(MA + "/link", json=server.link | {"ma_token": ""}).is_success
        assert store.path.read_bytes() == before
        monkeypatch.setattr(sys, "argv", ["twinforge", "probe"])
        main()
        output = capsys.readouterr().out
        assert local not in output and fallback not in output
        check_status(next(a for a in json.loads(output) if a["id"] == MA_ID), "local_encrypted")
    with TestClient(create_app(home)) as client:
        check_status(client.get(MA).json(), "local_encrypted")
        probe = client.post("/api/agents/probe").json()
        check_status(next(a for a in probe["items"] if a["id"] == MA_ID), "local_encrypted")
        verify = client.post(MA + "/verify", json=server.link).json()
        check_status(verify, "local_encrypted")
        assert verify["model_catalog"]["model_list_status"] == "ok"
        assert client.get(MA + "/models").json()["model_list_status"] == "ok"
        started = client.post(MA + "/start", json={"switch": True})
        check_status(started.json()["agent"], "local_encrypted")
        check_status(client.get("/api/health").json()["active_agent"], "local_encrypted")
        assert client.delete(MA + "/token").status_code == 409
        assert client.post(MA + "/test").json()["ok"]
        server.mode = "echo"
        reply = client.post(MA + "/test")
        assert not reply.json()["ok"] and local not in reply.text
        assert client.post(MA + "/stop").is_success
        server.token = fallback
        cleared = client.delete(MA + "/token")
        check_status(cleared.json(), "env")
        assert cleared.json()["linked"] and cleared.json()["model_catalog"] is None
        assert not store.path.exists()
        models = client.get(MA + "/models").json()
        assert not models["cached"] and models["model_list_status"] == "ok"
        check_status(client.post(MA + "/verify", json=server.link).json(), "env")
        monkeypatch.delenv("MA_TEST_TOKEN")
        check_status(client.delete(MA + "/token").json(), "none")
        assert client.get(MA + "/models").json()["model_list_status"] == "error"
        assert local not in client.get("/api/agents").text
    check_private(home, caplog, local, fallback)


def test_replace_unlink_and_isolation(client, server, monkeypatch, caplog):
    runtime = client.app.state.runtimes["default"]
    store = runtime.hosting.ma_tokens
    first = server.token
    assert client.post(MA + "/link", json=server.link | {"ma_token": first}).is_success
    initial = store.path.read_bytes()
    assert client.post(
        "/api/workspaces", json={"workspace_id": "other", "display_name": "other"}
    ).is_success
    check_status(client.get(MA + "?workspace=other").json(), "none")
    server.token = secrets.token_hex()
    update = server.link | {"ma_token": server.token}
    assert client.post(MA + "/verify", json=update).is_success
    assert store.path.read_bytes() == initial
    assert client.put(MA + "/link", json=server.link).status_code == 400
    assert store.path.read_bytes() == initial

    def fail(*args):
        raise ValueError(server.token)

    with monkeypatch.context() as patch:
        patch.setattr(runtime.hosting_store, "save_link", fail)
        failed = client.put(MA + "/link", json=update)
        assert failed.status_code == 422 and server.token not in failed.text
        assert store.path.read_bytes() == initial
    server.modes[0]["description"] = first
    result = client.put(MA + "/link", json=update)
    assert result.is_success and first not in result.text
    server.modes[0]["description"] = ""
    assert store.read().token.get_secret_value() == server.token
    assert client.post(MA + "/verify", json=server.link).is_success
    assert client.delete("/api/agents/mock/token").status_code == 404
    assert client.put(
        "/api/connectors/simulator/binding", json={"agent_id": MA_ID, "reassign": True}
    ).is_success
    assert client.delete(MA + "/link").status_code == 409
    assert store.read().token.get_secret_value() == server.token
    assert client.delete(MA + "/link?force=true").is_success
    assert not store.path.exists()
    check_status(client.get(MA).json(), "none")
    check_private(runtime.settings.home, caplog, first, server.token)


def test_default_environment_compatibility_and_fallback(client, server, monkeypatch):
    link = server.link.copy()
    del link["token_env_var"]
    monkeypatch.setenv(MA_TOKEN_ENV, server.token)
    assert resolve_ma_token() == server.token
    check_status(client.get(MA).json(), "env")
    check_status(client.post(MA + "/link", json=link).json()["agent"], "env")
    assert not client.app.state.runtimes["default"].hosting.ma_tokens.path.exists()
    monkeypatch.delenv(MA_TOKEN_ENV)
    check_status(client.post(MA + "/verify", json=link).json(), "none")
    assert client.put(MA + "/link", json=link | {"ma_token": server.token}).is_success
    check_status(client.delete(MA + "/token").json(), "none")
    monkeypatch.setenv(MA_TOKEN_ENV, server.token)
    check_status(client.get(MA).json(), "env")


async def test_standalone_client_keeps_environment_api(server, monkeypatch):
    monkeypatch.setenv(MA_TOKEN_ENV, server.token)
    transport = MAOpenAPIClient(server.base_url, server.workspace, server.agent)
    try:
        assert transport.headers()["Authorization"] == "Bearer " + server.token
    finally:
        await transport.close()
    result = await verify_ma_connection(server.base_url, token_env_var="bad-name")
    assert not result.ok and result.error_kind == "configuration"


def test_upstream_cursor_cannot_put_token_in_urls(client, server, caplog, monkeypatch):
    caplog.set_level(logging.DEBUG)
    assert client.post(MA + "/link", json=server.link | {"ma_token": server.token}).is_success
    route = server.route

    def echo(method, path, params, body, key):
        if path.endswith("/events"):
            return 200, {"items": [], "next_cursor": server.token, "has_more": True}
        return route(method, path, params, body, key)

    monkeypatch.setattr(server, "route", echo)
    reply = client.post(MA + "/test")
    assert not reply.json()["ok"] and "游标" in reply.json()["error"]
    assert server.token not in reply.text + caplog.text


def test_reject_literals_and_never_echo_validation(client, server, caplog, monkeypatch):
    caplog.set_level(logging.DEBUG)
    local = server.token = "LOCAL_" + secrets.token_hex(12).upper()
    new = "INPUT_" + secrets.token_hex(12).upper()
    assert client.post(MA + "/link", json=server.link | {"ma_token": local}).is_success
    server.calls.clear()
    body = server.link | {"ma_token": new}
    for secret in (local, new):
        for field in (
            "token_env_var",
            "model",
            "reply_model",
            "graph_model",
            "reasoning_effort",
            "base_url",
        ):
            value = server.base_url + "/" + secret if field == "base_url" else secret
            for path in ("/verify", "/link"):
                response = client.post(MA + path, json=body | {field: value})
                assert response.status_code == 422 and secret not in response.text
    for bad in ({"ma_token": [new]}, {"ma_token": new * 200}, {"ma_token": new + "\nx"}, {new: 1}):
        res = client.post(MA + "/verify", json=body | bad)
        assert res.status_code == 422 and new not in res.text
    assert (
        client.post("/api/agents/mock/verify", json={"protocol": "mock", "ma_token": new}).status_code
        == 422
    )
    changed = server.link | {"base_url": server.base_url + "/changed"}
    assert client.post(MA + "/verify", json=changed).status_code == 422
    assert client.patch(MA + "/models", json={"graph_model": local}).status_code == 422
    mock = "/api/agents/mock"
    assert client.patch(mock + "/models", json={"reply_model": local}).status_code == 422
    assert client.post(mock + "/verify", json={"protocol": "mock", "model": local}).status_code == 422
    assert client.put("/api/agents", json={"profiles": {"mock": {"effort": local}}}).status_code == 422
    for field in ("model", "effort"):
        assert client.put("/api/agents", json={"profiles": {MA_ID: {field: local}}}).status_code == 422
    assert not server.calls
    runtime = client.app.state.runtimes["default"]

    async def bad_value(*args):
        raise ValueError(new)

    monkeypatch.setattr(runtime.hosting, "verify", bad_value)
    error = client.post(MA + "/verify", json=body)
    assert error.status_code == 422 and new not in error.text
    check_private(runtime.settings.home, caplog, local, new)


@pytest.mark.parametrize("part", ["key", "file", "parent"])
def test_symlink_rejection(client, server, tmp_path, part):
    runtime = client.app.state.runtimes["default"]
    store = runtime.hosting.ma_tokens
    path = {"key": store.vault.key, "file": store.path, "parent": store.path.parent}[part]
    path.parent.mkdir(parents=True, exist_ok=True)
    dest = tmp_path / "target"
    path.symlink_to(dest)
    result = client.post(MA + "/link", json=server.link | {"ma_token": server.token})
    assert result.status_code == 422 and server.token not in result.text
    assert path.is_symlink() and not dest.exists()
    assert not client.get(MA).json()["linked"]


@pytest.mark.parametrize(
    "damage", ["key_mode", "file_mode", "tamper", "lost_key", "hardlink", "symlink"]
)
def test_damaged_secret_never_falls_back(client, server, monkeypatch, tmp_path, damage):
    runtime = client.app.state.runtimes["default"]
    store = runtime.hosting.ma_tokens
    assert client.post(MA + "/link", json=server.link | {"ma_token": server.token}).is_success
    monkeypatch.setenv("MA_TEST_TOKEN", server.token)
    server.calls.clear()
    if damage == "key_mode":
        store.vault.key.chmod(0o644)
    elif damage == "file_mode":
        store.path.chmod(0o640)
    elif damage == "lost_key":
        store.vault.key.unlink()
    elif damage == "hardlink":
        (tmp_path / "copy").hardlink_to(store.path)
    elif damage == "symlink":
        store.path.symlink_to(store.path.rename(tmp_path / "copy"))
    else:
        store.path.write_bytes(b"corrupt")
    with pytest.raises(HostingError):
        store.read()
    assert client.post(MA + "/verify", json=server.link).status_code == 422
    assert client.post(MA + "/start").status_code == 422
    assert client.get(MA + "/models").status_code == 422
    assert not server.calls
    check_status(client.get(MA).json(), "none")
    assert server.token not in client.get("/api/agents").text
    if damage in ("tamper", "lost_key"):
        assert client.get(MA).json()["reason"]
        recovered = client.delete(MA + "/token").json()
        check_status(recovered, "env")
        assert not recovered["reason"]


def test_ciphertext_bound_to_instance_and_workspace(client, server):
    runtime = client.app.state.runtimes["default"]
    mcp = {
        "id": MA_ID,
        "url": "https://mcp.example.com/mcp",
        "transport": "streamable_http",
        "auth_type": "bearer",
        "bearer_token": secrets.token_hex(),
    }
    assert client.post("/api/registry/mcp", json=mcp).status_code == 201
    vault = runtime.folder / "registry/mcp_secrets.enc.json"
    before = vault.read_bytes()
    assert client.post(MA + "/link", json=server.link | {"ma_token": server.token}).is_success
    store = runtime.hosting.ma_tokens
    for folder, aid in ((runtime.folder, "other"), (runtime.settings.directory("other"), MA_ID)):
        other = MATokenStore(runtime.settings.home, folder, aid)
        assert other.read() is None
        with other.change(SecretStr(secrets.token_hex()), server.base_url):
            pass
        assert other.read().token.get_secret_value() != server.token
        other.path.write_bytes(store.path.read_bytes())
        with pytest.raises(HostingError):
            other.read()
    check_status(client.delete(MA + "/token").json(), "none")
    assert vault.read_bytes() == before
    entry = runtime.registry.get(MA_ID, "workspace")
    assert runtime.extensions.vaults["workspace"].read(entry).bearer_token == mcp["bearer_token"]
