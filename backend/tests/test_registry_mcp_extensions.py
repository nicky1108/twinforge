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


@pytest.mark.parametrize("kind", ["file", "relative", "parent", "compat"])
def test_local_mcp_links(client, tmp_path, kind):
    home = tmp_path / "targets"
    path = AGENTS + "agy/mcps"
    config = home / (".agents/mcp.json" if kind == "compat" else ".gemini/antigravity/mcp_config.json")
    real = home / "config" / config.name
    real.parent.mkdir(parents=True)
    real.write_text(json.dumps({"other": 1, "mcpServers": {"foreign": {"command": "demo"}}}))
    link = config.parent if kind == "parent" else config
    link.parent.mkdir(parents=True)
    link.symlink_to(
        real.parent
        if kind == "parent"
        else os.path.relpath(real, link.parent)
        if kind == "relative"
        else real
    )
    before = link.readlink()
    inode = real.stat().st_ino
    assert client.get(path).json()["items"][0]["id"] == "foreign"
    if kind == "compat":
        assert client.delete(path + "/foreign/sync?allow_external=true").is_success
        assert json.loads(real.read_text()) == {"other": 1, "mcpServers": {}}
    else:
        assert client.post(API, json=ENTRY).is_success
        assert client.post(path + "/workspace/docs/sync").is_success
        data = json.loads(real.read_text())
        assert data["other"] == 1 and set(data["mcpServers"]) == {"foreign", "docs"}
    assert real.stat().st_ino != inode
    assert link.is_symlink() and link.readlink() == before


@pytest.mark.parametrize("location", [".gemini/antigravity/mcp_config.json", ".agents/mcp.json"])
@pytest.mark.parametrize(
    "internal",
    [
        "home/registry/mcp_secrets.enc.json",
        "home/registry/agent_sync_state.json",
        "home/registry/mcp_oauth/docs.json",
        "home/workspaces/default/registry/mcp_secrets.enc.json",
        "home/workspaces/other/data.json",
        ".twinforge/registry/mcp_secrets.enc.json",
    ],
)
def test_agent_links_cannot_access_twinforge_data(client, tmp_path, monkeypatch, location, internal):
    # Both the active data tree and the default one are within the trusted user home.
    monkeypatch.delenv("TWINFORGE_AGENT_TARGETS_HOME")
    assert client.post(API, json=ENTRY).is_success
    private = tmp_path / internal
    private.parent.mkdir(parents=True, exist_ok=True)
    before = b'{"mcpServers":{"foreign":{"command":"demo"}}}'
    private.write_bytes(before)
    private.chmod(0o600)
    inode = private.stat().st_ino
    link = tmp_path / location
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(private)
    path = AGENTS + "agy/mcps"
    for response in (
        client.get(path),
        client.post(path + "/workspace/docs/sync"),
        client.delete(path + "/foreign/sync?allow_external=true"),
    ):
        assert response.status_code == 422 and response.json()["code"] == "INVALID_MCP_CONFIG"
    assert private.read_bytes() == before and private.stat().st_ino == inode
    assert link.readlink() == private


def test_agent_link_cannot_create_missing_internal_file(client, tmp_path, monkeypatch):
    monkeypatch.delenv("TWINFORGE_AGENT_TARGETS_HOME")
    assert client.post(API, json=ENTRY).is_success
    private = tmp_path / "home/registry/mcp_oauth/new.json"
    config = tmp_path / ".claude.json"
    config.symlink_to(private)
    assert client.post(AGENTS + "claude-code/mcps/workspace/docs/sync").status_code == 422
    assert config.readlink() == private and not private.parent.exists()


@pytest.mark.parametrize("stage", ["write", "restore", "unlink"])
def test_internal_target_rechecked_on_write_and_rollback(client, tmp_path, monkeypatch, stage):
    from twinforge.registry import agent_targets
    from twinforge.storage import HostingError

    monkeypatch.delenv("TWINFORGE_AGENT_TARGETS_HOME")
    assert client.post(API, json=ENTRY).is_success
    private = tmp_path / "home/registry/mcp_secrets.enc.json"
    private.parent.mkdir(exist_ok=True)
    private.write_bytes(b'{"private":true}')
    folder = tmp_path / "config"
    folder.mkdir()
    target = folder / private.name
    if stage != "unlink":
        target.write_bytes(b'{"other":1}')
    link = tmp_path / ".claude.json"
    link.symlink_to(target)
    write = agent_targets._write

    def redirect(path, data, **kwargs):
        state = path.name == "agent_sync_state.json"
        if state == (stage != "write"):
            # Redirect an already resolved parent between the original check and the operation.
            folder.rename(tmp_path / "original")
            folder.symlink_to(private.parent)
            if state:
                raise HostingError(422, "INVALID_MCP_CONFIG", "模拟状态写入失败")
        write(path, data, **kwargs)

    monkeypatch.setattr(agent_targets, "_write", redirect)
    assert client.post(AGENTS + "claude-code/mcps/workspace/docs/sync").status_code == 422
    assert folder.is_symlink() and link.readlink() == target
    assert private.read_bytes() == b'{"private":true}'
    original = tmp_path / "original" / target.name
    assert not original.exists() if stage == "unlink" else original.read_bytes() == b'{"other":1}'


@pytest.mark.parametrize(
    "stage,operation",
    [
        ("read", "open"),
        ("temp", "open"),
        ("replace", "replace"),
        ("failed_replace", "replace"),
        ("restore", "open"),
        ("delete", "unlink"),
    ],
)
def test_mcp_parent_swap_at_file_operation(client, tmp_path, monkeypatch, stage, operation):
    from twinforge.registry import agent_targets
    from twinforge.storage import HostingError

    monkeypatch.delenv("TWINFORGE_AGENT_TARGETS_HOME")
    assert client.post(API, json=ENTRY).is_success
    private = tmp_path / "home/registry/mcp_secrets.enc.json"
    private.parent.mkdir(exist_ok=True)
    protected = b'{"mcpServers":{"privateTest":{"command":"private"}}}'
    private.write_bytes(protected)
    private.chmod(0o600)
    inode = private.stat().st_ino
    folder = tmp_path / "config"
    folder.mkdir()
    original = tmp_path / "original"
    parent_stat = folder.stat()
    target = folder / private.name
    before = b'{"mcpServers":{"publicTest":{"command":"public"}}}'
    if stage != "delete":
        target.write_bytes(before)
    link = tmp_path / ".claude.json"
    link.symlink_to(target)

    write = agent_targets._write
    rolling_back = False

    def fail_state(path, data, **kwargs):
        nonlocal rolling_back
        if path.name == "agent_sync_state.json":
            rolling_back = True
            raise HostingError(422, "INVALID_MCP_CONFIG", "模拟状态写入失败")
        return write(path, data, **kwargs)

    if stage in ("restore", "delete"):
        monkeypatch.setattr(agent_targets, "_write", fail_state)

    perform = getattr(os, operation)

    def swap_before_syscall(name, *args, **kwargs):
        fd = kwargs.get("src_dir_fd" if operation == "replace" else "dir_fd")
        in_folder = (
            os.path.samestat(os.fstat(fd), parent_stat)
            if fd is not None
            else os.path.dirname(name) == str(folder)
        )
        if (
            in_folder
            and not original.exists()
            and rolling_back == (stage in ("restore", "delete"))
            and (operation != "open" or bool(args[0] & os.O_CREAT) == (stage != "read"))
        ):
            folder.rename(original)
            folder.symlink_to(private.parent)
            if stage == "failed_replace":
                raise OSError("模拟替换失败")
        return perform(name, *args, **kwargs)

    monkeypatch.setattr(os, operation, swap_before_syscall)
    api = AGENTS + "claude-code/mcps"
    response = client.get(api) if stage == "read" else client.post(api + "/workspace/docs/sync")
    assert folder.is_symlink() and link.readlink() == target
    assert private.read_bytes() == protected and private.stat().st_ino == inode
    if stage == "read":
        assert "privateTest" not in response.text and "publicTest" in response.text
    else:
        assert response.status_code == 422
    if stage == "delete":
        assert not list(original.iterdir())
    else:
        assert [p.name for p in original.iterdir()] == [target.name]
        assert (original / target.name).read_bytes() == before


@pytest.mark.parametrize("write", [False, True])
def test_mcp_parent_swap_after_guard_rejects_new_symlink(tmp_path, monkeypatch, write):
    from twinforge.registry import files
    from twinforge.storage import HostingError

    private = tmp_path / ".twinforge"
    private.mkdir()
    protected = private / "file"
    protected.write_bytes(b"private")
    folder = tmp_path / "config"
    folder.mkdir()
    link = tmp_path / "alias"
    link.symlink_to("config")
    path = link / "file"
    access = {"allow_symlink_under": tmp_path, "excluded_roots": (private,)}
    guard = files.guard

    def redirect(p, *args, **kwargs):
        resolved = guard(p, *args, **kwargs)
        if p == path:
            folder.rename(tmp_path / "original")
            folder.symlink_to(private)
        return resolved

    monkeypatch.setattr(files, "guard", redirect)
    with pytest.raises(HostingError) as error:
        if write:
            files.write_bytes(path, b"new", **access)
        else:
            files.read_bytes(path, **access)
    assert error.value.status_code == 422 and folder.is_symlink()
    assert protected.read_bytes() == b"private"


def test_mcp_parent_swap_during_mkdir(tmp_path, monkeypatch):
    from twinforge.registry.files import write_bytes

    folder = tmp_path / "config"
    folder.mkdir()
    private = tmp_path / ".twinforge"
    private.mkdir()
    original = tmp_path / "original"
    mkdir = os.mkdir

    def redirect(name, *args, **kwargs):
        if os.path.basename(name) == "missing":
            folder.rename(original)
            folder.symlink_to(private)
        return mkdir(name, *args, **kwargs)

    monkeypatch.setattr(os, "mkdir", redirect)
    write_bytes(
        folder / "missing/file", b"new", allow_symlink_under=tmp_path, excluded_roots=(private,)
    )
    assert not list(private.iterdir())
    assert (original / "missing/file").read_bytes() == b"new"


@pytest.mark.parametrize("exists", [False, True])
def test_link_rollback_and_retry(client, tmp_path, monkeypatch, exists):
    from twinforge.registry import agent_targets
    from twinforge.storage import HostingError

    root = tmp_path / "targets"
    link = root / ".codex/config.toml"
    real = root / "config/config.toml"
    link.parent.mkdir(parents=True)
    link.symlink_to("../config/config.toml")
    before = b"other = 123\n"
    if exists:
        real.parent.mkdir()
        real.write_bytes(before)
    assert client.post(API, json=ENTRY).is_success
    write = agent_targets._write

    def fail_state(path, data, **kwargs):
        if path.name == "agent_sync_state.json":
            assert "docs" in tomllib.loads(real.read_text())["mcp_servers"]
            raise HostingError(422, "INVALID_MCP_CONFIG", "模拟状态文件写入失败")
        write(path, data, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(agent_targets, "_write", fail_state)
        assert client.post(SYNC).status_code == 422
    assert link.is_symlink() and str(link.readlink()) == "../config/config.toml"
    assert real.read_bytes() == before if exists else not real.exists()
    assert client.post(SYNC).is_success
    assert link.is_symlink() and "docs" in tomllib.loads(real.read_text())["mcp_servers"]


@pytest.mark.parametrize(
    "kind",
    ["live", "dangling", "cycle", "reenter", "directory", "hardlink", "oversize", "fifo", "state"],
)
def test_unsafe_mcp_target(client, tmp_path, kind):
    root = tmp_path / "targets"
    link = root / ".codex/config.toml"
    link.parent.mkdir(parents=True)
    dest = root / "data"
    outside = tmp_path / "outside"
    if kind in ("live", "dangling", "reenter"):
        if kind == "live":
            outside.write_text("other = 1")
        elif kind == "reenter":
            outside.symlink_to(dest)
        dest = outside
    elif kind == "cycle":
        dest.symlink_to(link)
    elif kind == "directory":
        dest.mkdir()
    elif kind == "hardlink":
        dest.write_text("other = 1")
        outside.hardlink_to(dest)
    elif kind == "oversize":
        dest.write_bytes(b" " * (8 * 1024 * 1024 + 1))
    elif kind == "fifo":
        os.mkfifo(dest)
    elif kind == "state":
        state = tmp_path / "home/registry/agent_sync_state.json"
        state.parent.mkdir(exist_ok=True)
        state.symlink_to(state.parent / "other")
    link.symlink_to(dest)
    assert client.post(API, json=ENTRY).is_success
    assert client.get(AGENTS + "codex/mcps").status_code == 422
    assert client.post(SYNC).status_code == 422
    assert link.is_symlink() and link.readlink() == dest
    if kind in ("live", "hardlink"):
        assert outside.read_text() == "other = 1"
    if kind in ("dangling", "state", "reenter"):
        assert not dest.exists()


def test_mcp_guard_strict_and_trusted_modes(tmp_path):
    from twinforge.registry.files import guard, read_bytes, write_bytes
    from twinforge.storage import HostingError

    root = tmp_path / "root"
    root.mkdir()
    file = root / "data"
    file.write_bytes(b"ok")
    link = root / "link"
    link.symlink_to(file)
    for action in (
        lambda: guard(link),
        lambda: guard(root / "dir/../data", allow_symlink_under=root),
        lambda: guard(root, allow_symlink_under=root),
        lambda: guard(file, allow_symlink_under=root.parents[-1]),
        lambda: read_bytes(file, private=True, allow_symlink_under=root),
        lambda: read_bytes(link, private=True),
        lambda: write_bytes(link, b"new"),
    ):
        with pytest.raises(HostingError) as error:
            action()
        assert error.value.status_code == 422
    (root / "hard").hardlink_to(file)
    with pytest.raises(HostingError):
        write_bytes(link, b"new", allow_symlink_under=root)
    assert link.is_symlink() and file.read_bytes() == b"ok"


def test_root_alias_and_multiple_hops(tmp_path):
    from twinforge.registry.files import guard, read_bytes, write_bytes
    from twinforge.storage import HostingError

    root = tmp_path / "home"
    root.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(root)
    path = alias / "folder/config.json"
    (root / "folder").symlink_to("actual")
    (root / "actual").mkdir()
    path.symlink_to(alias / "first")
    (root / "first").symlink_to("last")
    assert read_bytes(path, allow_symlink_under=alias) is None
    write_bytes(path, b"{}", allow_symlink_under=alias)
    assert (root / "last").read_bytes() == b"{}"
    assert path.is_symlink() and (root / "first").is_symlink()
    with pytest.raises(HostingError):
        guard(path)
    cycle = tmp_path / "loop"
    cycle.symlink_to(cycle)
    with pytest.raises(HostingError) as exc:
        guard(cycle / "file", allow_symlink_under=cycle)
    assert exc.value.status_code == 422


@pytest.mark.parametrize(
    "agent,variable,filename,key",
    [
        ("codex", "CODEX_HOME", "config.toml", "mcp_servers"),
        ("opencode", "OPENCODE_CONFIG_DIR", "opencode.json", "mcp"),
        ("hermes", "HERMES_HOME", "mcp.json", "mcpServers"),
    ],
)
def test_agent_env_outside_home(client, tmp_path, monkeypatch, agent, variable, filename, key):
    monkeypatch.delenv("TWINFORGE_AGENT_TARGETS_HOME")
    home = tmp_path / "user"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    folder = tmp_path / "external" / agent
    monkeypatch.setenv(variable, str(folder))
    path = AGENTS + agent + "/mcps"
    assert client.post(API, json=ENTRY).is_success
    assert client.post(path + "/workspace/docs/sync").is_success
    data = (tomllib if agent == "codex" else json).loads((folder / filename).read_text())
    assert data[key]["docs"]["url"] == ENTRY["url"]
    assert client.get(path).json()["items"][0]["sync_status"] == "synced"


def test_agent_env_under_home_alias(client, tmp_path, monkeypatch):
    home = tmp_path / "user"
    folder = home / "my_codex"
    folder.mkdir(parents=True)
    alias = tmp_path / "alias"
    alias.symlink_to(home)
    monkeypatch.delenv("TWINFORGE_AGENT_TARGETS_HOME")
    monkeypatch.setenv("HOME", str(alias))
    monkeypatch.setenv("CODEX_HOME", "~/my_codex")
    config = folder / "config.toml"
    config.symlink_to(alias / "my_codex/actual.toml")
    assert client.post(API, json=ENTRY).is_success
    assert client.post(SYNC).is_success
    assert config.is_symlink() and config.readlink() == alias / "my_codex/actual.toml"
    assert "docs" in tomllib.loads((folder / "actual.toml").read_text())["mcp_servers"]
    assert client.get(AGENTS + "codex/mcps").json()["items"][0]["sync_status"] == "synced"


@pytest.mark.parametrize("destination", ["alias", "canonical", "relative"])
def test_default_agy_config_under_home_alias(client, tmp_path, monkeypatch, destination):
    monkeypatch.delenv("TWINFORGE_AGENT_TARGETS_HOME")
    home = tmp_path / "user"
    alias = tmp_path / "alias"
    alias.symlink_to(home)
    monkeypatch.setenv("HOME", str(alias))
    config = home / ".gemini/antigravity/mcp_config.json"
    real = home / ".gemini/config/mcp_config.json"
    config.parent.mkdir(parents=True)
    real.parent.mkdir()
    real.write_text('{"mcpServers":{"foreign":{"command":"demo"}}}')
    link = {
        "alias": alias / real.relative_to(home),
        "canonical": real,
        "relative": "../config/mcp_config.json",
    }[destination]
    config.symlink_to(link)
    path = AGENTS + "agy/mcps"
    assert client.get(path).raise_for_status().json()["items"][0]["id"] == "foreign"
    assert client.post(API, json=ENTRY).is_success
    assert client.post(path + "/workspace/docs/sync").is_success
    assert set(json.loads(real.read_text())["mcpServers"]) == {"docs", "foreign"}
    assert str(config.readlink()) == str(link)
    item = client.get(path).raise_for_status().json()["items"][0]
    assert item["sync_status"] == "synced" and item["config_path"] == str(config)


@pytest.mark.parametrize("kind", ["traversal", "escape", "reenter", "cycle"])
def test_default_agy_alias_confines_links(client, tmp_path, monkeypatch, kind):
    monkeypatch.delenv("TWINFORGE_AGENT_TARGETS_HOME")
    home = tmp_path / "user"
    alias = tmp_path / "alias"
    alias.symlink_to(home)
    config = home / ".gemini/antigravity/mcp_config.json"
    config.parent.mkdir(parents=True)
    outside = tmp_path / "outside"
    if kind == "traversal":
        (tmp_path / "sub").mkdir()
        alias = tmp_path / "sub/../alias"
        config.symlink_to(home / "real.json")
    elif kind == "cycle":
        config.symlink_to(alias / config.relative_to(home))
    else:
        if kind == "reenter":
            outside.symlink_to(home / "real.json")
        config.symlink_to(outside)
    monkeypatch.setenv("HOME", str(alias))
    assert client.post(API, json=ENTRY).is_success
    path = AGENTS + "agy/mcps"
    assert client.get(path).status_code == 422
    assert client.post(path + "/workspace/docs/sync").status_code == 422
    assert config.is_symlink() and not outside.exists() and not (home / "real.json").exists()


@pytest.mark.parametrize("kind", ["escape", "reenter", "cycle"])
def test_agent_env_confines_config_links(client, tmp_path, monkeypatch, kind):
    monkeypatch.delenv("TWINFORGE_AGENT_TARGETS_HOME")
    folder = tmp_path / "my_codex"
    folder.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(folder))
    config = folder / "config.toml"
    outside = tmp_path / "other.toml"  # Still inside HOME, but outside CODEX_HOME.
    if kind == "reenter":
        outside.symlink_to(folder / "actual.toml")
    config.symlink_to(config if kind == "cycle" else outside)
    assert client.post(API, json=ENTRY).is_success
    assert client.get(AGENTS + "codex/mcps").status_code == 422
    assert client.post(SYNC).status_code == 422
    assert config.is_symlink() and not outside.exists()


def test_agent_env_parent_traversal(client, tmp_path, monkeypatch):
    monkeypatch.delenv("TWINFORGE_AGENT_TARGETS_HOME")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "nested/../config"))
    assert client.post(API, json=ENTRY).is_success
    assert client.post(SYNC).status_code == 422
    assert not (tmp_path / "config/config.toml").exists()
