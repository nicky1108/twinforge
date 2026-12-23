"""End-to-end MCP registry tests with isolated targets, local processes and mock transports."""

import json
import os
import secrets
import sys
import tomllib
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import test_ec_oauth
from test_ec_oauth import ORIGIN, URL
from twinforge.knowledge import ec_http
from twinforge.registry import mcp_probe
from twinforge.registry.mcp_oauth import CALLBACK

mock_provider = test_ec_oauth.provider

API = "/api/registry/mcp"
ENTRY = {"id": "docs", "url": "https://mcp.example.com/mcp", "transport": "streamable_http"}
ITEM = API + "/workspace/docs"
AGENTS = "/api/agents/"
SYNC = AGENTS + "codex/mcps/workspace/docs/sync"


def test_private_binding_and_projection(client, tmp_path):
    token, value = secrets.token_urlsafe(), secrets.token_urlsafe()
    payload = {
        **ENTRY,
        "auth_type": "bearer",
        "bearer_token": token,
        "headers": [{"name": "X-Test", "value": value}],
    }
    result = client.post(API, json=payload)
    assert result.status_code == 201, result.text
    assert result.json()["item"]["transport"] == "streamable-http"
    assert client.post(API, json=payload).status_code == 409
    home = tmp_path / "home"
    registry = home / "workspaces/default/registry"
    vault = registry / "mcp_secrets.enc.json"
    assert vault.stat().st_mode & 0o777 == 0o600
    assert (home / "mcp_secrets.key").stat().st_mode & 0o777 == 0o600
    assert "ciphertext" in json.loads(vault.read_text())["entries"]["docs"]
    for response in [
        result.text,
        client.get("/api/registry").text,
        client.get(AGENTS + "codex/mcps").text,
        client.get("/api/registry/projection?target=codex").text,
        vault.read_text(),
        (registry / "entries.yaml").read_text(),
    ]:
        assert token not in response and value not in response
    for patch in (
        {"url": ENTRY["url"] + "/other"},
        {"api_key_header": "X-Auth"},
        {"auth_type": "api_key"},
    ):
        assert client.put(ITEM, json={"id": "docs", **patch}).status_code == 422
    assert client.put(ITEM, json={**ENTRY, "description": "updated"}).is_success
    assert client.post(SYNC, json={}).is_success
    target = tmp_path / "targets/.codex/config.toml"
    assert token not in target.read_text()
    res = client.post(SYNC, json={"include_secrets": True})
    assert res.is_success and token not in res.text
    assert target.stat().st_mode & 0o777 == 0o600
    headers = tomllib.loads(target.read_text())["mcp_servers"]["docs"]["http_headers"]
    assert headers == {"Authorization": "Bearer " + token, "X-Test": value}
    assert client.put(ITEM, json={"id": "docs", "clear_secret": True, "headers": []}).is_success
    assert client.delete("/api/registry/workspace/docs").is_success
    assert not json.loads(vault.read_text())["entries"]


@pytest.mark.parametrize("part", ["registry", "registry/mcp_secrets.enc.json", "mcp_secrets.key"])
def test_reject_symlink(client, tmp_path, part):
    link = tmp_path / "home" / part
    link.parent.mkdir(exist_ok=True)
    link.symlink_to(tmp_path / "outside")
    res = client.post(
        API, json={**ENTRY, "scope": "global", "auth_type": "api_key", "api_key": secrets.token_hex()}
    )
    assert res.status_code == 422 and not (tmp_path / "outside").exists()


@pytest.mark.parametrize(
    "url",
    [
        "http://public.example.com",
        "https://a:b@example.com",
        "https://example.com?x",
        "https://example.com#x",
        "https://example.com\n",
    ],
)
def test_bad_endpoint(client, url):
    res = client.post(API, json={**ENTRY, "url": url})
    assert res.status_code == 422 and res.json()["code"] == "INVALID_MCP_CONFIG"


@pytest.mark.parametrize(
    "name", ["Mcp-Session-Id", "Host", "X-Forwarded-Host", "Content-Type", "Proxy-Authorization"]
)
def test_header_reserved(client, name):
    assert (
        client.post(API, json={**ENTRY, "headers": [{"name": name, "value": "demo"}]}).status_code
        == 422
    )


def test_import(client):
    token = secrets.token_hex()
    server = {"httpUrl": ENTRY["url"], "headers": {"Authorization": "Bearer " + token}}
    local = {"command": "uvx", "args": ["demo"], "env": {"KEY": "${TEST_KEY}"}}
    path = API + "/parse-json"
    raw = json.dumps({"mcpServers": {"cloud": server, "local": local}})
    assert len(client.post(path, json={"raw_json": raw}).json()["candidates"]) == 2
    imported = {"raw_json": raw, "selected_server": "cloud"}
    preview = client.post(path, json=imported)
    assert preview.json()["config"]["auth_type"] == "bearer" and token not in preview.text
    res = client.post(API, json={**ENTRY, "auth_type": "bearer", "imported": imported})
    assert res.json()["item"]["secret_configured"] and token not in res.text
    assert (
        client.post(path, json={"raw_json": json.dumps(local)}).json()["config"]["env_refs"]
        == local["env"]
    )
    assert (
        client.post(path, json={"raw_json": json.dumps(server)}).json()["config"]["url"] == ENTRY["url"]
    )
    for bad in [{**local, "env": {"KEY": token}}, {**local, "args": ["--token", token]}]:
        res = client.post(path, json={"raw_json": json.dumps(bad)})
        assert res.status_code == 422 and token not in res.text
    assert client.post(path, json={"raw_json": "x" * 262144}).status_code == 413


@pytest.mark.parametrize("auth", ["none", "bearer", "api_key"])
def test_live_tools(client, auth, monkeypatch):
    token = secrets.token_urlsafe()

    def handle(req):
        assert req.headers.get("authorization") == ("Bearer " + token if auth != "none" else None)
        rpc = json.loads(req.content)
        if rpc["method"] == "initialize":
            result = {"protocolVersion": "2025-03-26"}
        elif rpc["method"] == "notifications/initialized":
            return httpx.Response(202)
        elif rpc["params"].get("cursor"):
            result = {"tools": [{"name": "write", "description": "example"}]}
        else:
            result = {
                "tools": [{"name": "read", "description": token if auth != "none" else ""}],
                "nextCursor": "next",
            }
        return httpx.Response(200, json={"id": rpc["id"], "result": result})

    monkeypatch.setattr(ec_http, "safe_transport", lambda: httpx.MockTransport(handle))
    body = {"url": "http://127.0.0.1:8001/mcp", "auth_type": auth, "api_key_header": "Authorization"}
    if auth != "none":
        body["api_key" if auth == "api_key" else "bearer_token"] = token
    res = client.post(API + "/test", json=body)
    assert res.json()["ok"] and [t["name"] for t in res.json()["tools"]] == ["read", "write"]
    assert token not in res.text


def test_oauth_flow(client, tmp_path, mock_provider):
    provider = mock_provider
    assert client.post(API, json={**ENTRY, "url": URL, "auth_type": "oauth"}).is_success
    check = lambda: client.post(API + "/test", json={"id": "docs"})
    assert check().json()["oauth_discovery"]["authorization_servers"] == ["auth.example.com"]
    start = client.post(ITEM + "/oauth/start", json={"redirect_origin": ORIGIN}).json()
    q = parse_qs(urlsplit(start["authorization_url"]).query)
    assert q["redirect_uri"] == [ORIGIN + CALLBACK] and q["code_challenge_method"] == ["S256"]
    provider.token_body["expires_in"] = 1
    params = {"state": start["state"], "code": provider.code}
    res = client.get(CALLBACK, params=params, headers={"Origin": "https://auth.example.com"})
    assert "twinforge:mcp-oauth-callback" in res.text and res.status_code == 200
    assert client.get(CALLBACK, params=params).status_code == 400
    provider.token_body["expires_in"] = 3600
    assert check().json()["ok"] and provider.forms[-1]["grant_type"] == "refresh_token"
    file = tmp_path / "home/workspaces/default/registry/mcp_oauth/docs.json"
    assert file.stat().st_mode & 0o777 == 0o600
    assert not any(t in file.read_text() + res.text for t in provider.hidden)
    assert client.post(SYNC, json={"include_secrets": True}).is_success
    assert provider.access not in (tmp_path / "targets/.codex/config.toml").read_text()
    assert client.post(ITEM + "/oauth/disconnect", json={}).json()["oauth"]["state"] == "unauthorized"
    assert not file.exists()


def test_stdio(client, monkeypatch, tmp_path):
    program = tmp_path / "stub.py"
    program.write_text("""import os,json,sys
assert 'NO_PASS' not in os.environ and os.environ['INPUT']
for line in sys.stdin:
    rpc=json.loads(line)
    if 'id' not in rpc:continue
    result={'protocolVersion':'2025-03-26'} if rpc['id']==1 else {'tools':[{'name':'demo','description':os.environ['INPUT']}]}
    print(json.dumps({'id':rpc['id'],'result':result}),flush=True)
""")
    secret = secrets.token_hex()
    monkeypatch.setenv("NO_PASS", secret)
    monkeypatch.setenv("ALLOWED_INPUT", secret)
    payload = {
        "transport": "stdio",
        "command": sys.executable,
        "args": [str(program)],
        "env_refs": {"INPUT": "${ALLOWED_INPUT}"},
    }
    res = client.post(API + "/test", json=payload)
    assert res.json()["ok"] and res.json()["tools"][0]["name"] == "demo" and secret not in res.text
    pid = tmp_path / "pid"
    program.write_text(
        f"import time,os\nopen({str(pid)!r},'w').write(str(os.getpid()))\ntime.sleep(60)"
    )
    monkeypatch.setattr(mcp_probe, "STDIO_TIMEOUT", 0.4)
    result = client.post(API + "/test", json=payload)
    assert not result.json()["ok"]
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid.read_text()), 0)


@pytest.mark.parametrize(
    ("agent", "location", "key"),
    [
        ("codex", ".codex/config.toml", "mcp_servers"),
        ("claude-code", ".claude.json", "mcpServers"),
        ("agy", ".gemini/antigravity/mcp_config.json", "mcpServers"),
        ("opencode", ".config/opencode/opencode.json", "mcp"),
    ],
)
def test_sync_matrix(client, tmp_path, agent, location, key):
    file = tmp_path / "targets" / location
    file.parent.mkdir(parents=True)
    file.write_text(
        'other = 1\n[mcp_servers.foreign]\ncommand="demo"\n'
        if agent == "codex"
        else json.dumps({"other": 1, key: {"foreign": {"command": "demo"}}})
    )
    path = AGENTS + agent + "/mcps"

    def states():
        return {i["id"]: i["sync_status"] for i in client.get(path).json()["items"]}

    assert client.post(API, json=ENTRY).is_success
    assert states() == {"docs": "not_synced", "foreign": "external"}
    assert client.post(path + "/workspace/docs/sync").is_success
    assert states()["docs"] == "synced"
    data = (tomllib if agent == "codex" else json).loads(file.read_text())
    assert data["other"] == 1 and "foreign" in data[key]
    assert client.put(ITEM, json={"id": "docs", "url": ENTRY["url"] + "/v2"}).is_success
    assert states()["docs"] == "outdated"
    assert client.delete(path + "/docs/sync").is_success
    assert client.delete(path + "/foreign/sync").status_code == 409
    assert client.delete(path + "/foreign/sync?allow_external=true").is_success
    assert client.post(AGENTS + "mock/mcps/workspace/docs/sync").status_code == 409
    assert not client.get(AGENTS + "extensions/summary").json()["items"][agent]["mcp_synced_count"]


def test_sync_rotation_and_manual_changes(client, tmp_path):
    secret = secrets.token_urlsafe()
    body = {
        **ENTRY,
        "auth_type": "api_key",
        "api_key": secret,
        "sync_to_agent_id": "codex",
        "include_secrets": True,
    }
    assert client.post(API, json=body).json()["sync"]["sync_status"] == "synced"

    def status():
        return client.get(AGENTS + "codex/mcps").json()["items"][0]["sync_status"]

    assert status() == "synced"
    assert client.put(ITEM, json={"id": "docs", "api_key": secrets.token_urlsafe()}).is_success
    assert status() == "outdated"
    assert client.post(SYNC).is_success
    config = tmp_path / "targets/.codex/config.toml"
    assert secret not in config.read_text()
    assert status() == "synced"
    config.write_text('[mcp_servers.docs]\nurl="https://example.com/other"')
    assert status() == "outdated"
    config.write_text("broken = [")
    assert client.post(SYNC).status_code == 422
    assert config.read_text() == "broken = ["
    config.unlink()
    config.symlink_to(tmp_path / "elsewhere")
    assert client.post(SYNC).status_code == 422
    assert not (tmp_path / "elsewhere").exists()


@pytest.mark.parametrize("damage", ["link", "hardlink", "mode", "oversize"])
def test_private_file_tamper(client, tmp_path, damage):
    assert client.post(
        API, json={**ENTRY, "auth_type": "bearer", "bearer_token": secrets.token_hex()}
    ).is_success
    vault = tmp_path / "home/workspaces/default/registry/mcp_secrets.enc.json"
    if damage == "link":
        vault.symlink_to(vault.rename(tmp_path / "other"))
    elif damage == "hardlink":
        (tmp_path / "other").hardlink_to(vault)
    elif damage == "mode":
        vault.chmod(0o644)
    else:
        vault.write_bytes(b" " * 262145)
    assert client.post(SYNC, json={"include_secrets": True}).status_code == 422
    assert client.put(ITEM, json=ENTRY).status_code == 422


def test_multi_workspace_global_oauth_and_local_vault(client, tmp_path, mock_provider):
    assert client.post(
        "/api/workspaces", json={"workspace_id": "beta", "display_name": "测试空间"}
    ).is_success
    for query in ("", "?workspace=beta"):
        assert client.post(
            API + query, json={**ENTRY, "auth_type": "api_key", "api_key": secrets.token_urlsafe()}
        ).is_success
    left = tmp_path / "home/workspaces/default/registry/mcp_secrets.enc.json"
    right = tmp_path / "home/workspaces/beta/registry/mcp_secrets.enc.json"
    assert left.read_bytes() != right.read_bytes()
    left.write_bytes(right.read_bytes())
    assert client.post(SYNC, json={"include_secrets": True}).status_code == 422
    assert client.post(
        API, json={**ENTRY, "url": URL, "auth_type": "oauth", "scope": "global"}
    ).is_success
    start = client.post(
        API + "/global/docs/oauth/start?workspace=beta", json={"redirect_origin": ORIGIN}
    ).json()
    result = client.get(CALLBACK, params={"state": start["state"], "code": mock_provider.code})
    assert (
        result.is_success
        and '"workspace": "beta"' in result.text
        and '"scope": "global"' in result.text
    )


def test_sse_probe(client, monkeypatch):
    responses = 'event: endpoint\ndata: /messages\n\ndata: {"id":1,"result":{"protocolVersion":"2025-03-26"}}\n\ndata: {"id":2,"result":{"tools":[{"name":"read"}]}}\n\n'

    def handle(req):
        if req.method == "GET":
            return httpx.Response(200, text=responses, headers={"Content-Type": "text/event-stream"})
        assert req.url.path == "/messages"
        return httpx.Response(202)

    monkeypatch.setattr(ec_http, "safe_transport", lambda: httpx.MockTransport(handle))
    res = client.post(API + "/test", json={"url": "http://127.0.0.1:8080/sse", "transport": "sse"})
    assert res.json()["tools"] == [{"name": "read", "description": ""}]
