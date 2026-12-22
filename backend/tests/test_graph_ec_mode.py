"""Workspace and privacy contracts for the personal graph's EC view, fully offline."""

import asyncio
import json
import logging
import secrets
import socket
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from unittest.mock import AsyncMock

import httpx
import pytest
import yaml
from twinforge.config import EnterpriseContextConfig, Settings
from twinforge.knowledge.ec_probe import Discovery
from twinforge.knowledge.ec_secrets import ECSecrets
from twinforge.knowledge.enterprise_context import (
    build_acp_mcp_servers,
    build_agy_mcp_settings,
    evaluate_acp_permission,
)
from twinforge.storage import now_ms

GRAPH = "/api/graph/config"
EC = "/api/knowledge/enterprise-context"
URL = "https://mcp.example.com/oauth/server/demo"


def test_graph_legacy_defaults_and_switch_preserves_all_sources(client, tmp_path, monkeypatch):
    r = client.app.state.runtimes["default"]
    workspace = r.folder / "workspace.yaml"
    old = yaml.safe_load(workspace.read_text())
    old["graph_context"].pop("mode")
    old.pop("enterprise_context")
    workspace.write_text(yaml.safe_dump(old))
    assert Settings().load().graph_context.mode == "local"
    assert client.get(GRAPH).json()["graph_mode"] == "local"
    style = tmp_path / "style.txt"
    style.write_text("简洁")
    assert client.put(
        GRAPH, json={"owner_entity_id": "owner", "readonly_style_file": str(style)}
    ).is_success
    graph = r.graph
    graph.record_ledger_signal(
        {
            "dedup_key": "a",
            "connector_id": "simulator",
            "conv_hash": "1",
            "bucket": "todo",
            "title": "事项",
            "summary": "提要",
            "tag": "待办",
            "source_label": "单聊",
            "updated_at": "2026-01-01",
            "updated_at_ms": now_ms(),
        }
    )
    signals = graph.list_ledger_signals()
    assert signals
    before = Settings().load()
    index = graph.graph()
    monkeypatch.setattr(graph, "rebuild_index", lambda: pytest.fail("unexpected rebuild"))
    with client.websocket_connect("/ws/events") as socket_:
        assert socket_.receive_json()["type"] == "connected"
        client.portal.call(r._curation_lock.acquire)
        try:
            for key, mode in [("graph_mode", "qwenwork_ec"), ("mode", "local")]:
                response = client.put(GRAPH, json={key: mode})
                assert response.is_success
                data = response.json()
                assert data["graph_mode"] == data["graph_context"]["mode"] == mode
                assert client.get(GRAPH).json() == data
                assert client.get("/api/health").json()["graph_mode"] == mode
                assert socket_.receive_json() == {"type": "graph_config_updated", **data}
                saved = Settings().load()
                assert saved.graph_context.mode == mode
                saved.graph_context.mode = "local"
                assert saved == before
                assert (
                    r.graph is graph
                    and graph.graph() == index
                    and graph.list_ledger_signals() == signals
                )
                assert style.read_text() == "简洁"
        finally:
            r._curation_lock.release()
    for bad in ({"graph_mode": "unknown"}, {"graph_mode": "local", "mode": "qwenwork_ec"}):
        assert client.put(GRAPH, json=bad).status_code == 422


def connector(secret):
    return {
        "server_url": URL,
        "display_name": "EC 示例",
        "description": "检索企业知识",
        "auth_type": "api_key",
        "transport": "sse",
        "api_key": secret,
        "headers": [{"name": "X-Tenant", "value": secret[::-1], "sensitive": False}],
        "allowed_tools": ["context_graph_ask"],
    }


def test_private_storage_roundtrip_rollback_and_rebinding(client, monkeypatch, caplog):
    r = client.app.state.runtimes["default"]
    secret = secrets.token_hex(20)
    path = r.folder / "ec_secrets.json"
    put = client.put(EC, json=connector(secret))
    assert put.is_success
    public = put.json()
    assert public["api_key_configured"] and public["headers"][0]["masked_value"] == "已设置"
    assert public["server_url_configured"] and not public["server_url"]
    assert client.get(EC).json() == public
    assert path.stat().st_mode & 0o777 == 0o600
    assert json.loads(path.read_text())["api_key"] == secret
    original = path.read_bytes()
    assert client.put(EC, json={**public, "api_key": ""}).json() == public
    assert client.put(EC, json={"enabled": True, "preferred_tool": "context_graph_ask"}).json() == {
        **public,
        "enabled": True,
    }
    assert client.put(EC, json={"headers": [{"name": "X-Tenant", "value": ""}]}).is_success
    assert path.read_bytes() == original
    status = client.get(EC + "/status")
    assert status.json()["connection_state"] == "configured" and status.json()["token_stores"] == []
    for change in (
        {"server_url": URL + "-2"},
        {"server_name": "other"},
        {"api_key_header": "X-API-Key"},
        {"auth_type": "oauth"},
    ):
        assert client.post(EC + "/test", json=change).status_code == 422
        assert client.put(EC, json=change).status_code == 422
    with monkeypatch.context() as m:

        def fail(*args):
            raise OSError(secret)

        m.setattr(r.settings, "save", fail)
        response = client.put(EC, json={"api_key": secret + "2"})
        assert response.status_code == 500 and secret not in response.text
        assert path.read_bytes() == original
    for value in (secret, secret[::-1]):
        assert value not in put.text + status.text + caplog.text
        for item in r.folder.glob("*"):
            if item.is_file() and item != path:
                assert value.encode() not in item.read_bytes()
    assert client.put(EC, json={"headers": []}).is_success
    assert not json.loads(path.read_text())["headers"]
    assert client.put(EC, json={"clear_api_key": True}).json()["api_key_configured"] is False
    assert not path.exists()


def test_private_file_and_knowledge_isolation(client, tmp_path):
    from twinforge.knowledge import KnowledgeSource

    r = client.app.state.runtimes["default"]
    secret = secrets.token_hex(30)
    other = tmp_path / "other.json"
    other.write_text(secret)
    path = r.folder / "ec_secrets.json"
    path.symlink_to(other)
    assert client.put(EC, json=connector(secret)).status_code == 422
    assert other.read_text() == secret
    path.unlink()
    assert client.put(EC, json=connector(secret)).is_success
    assert client.post(
        "/api/workspaces", json={"workspace_id": "two", "display_name": "演示"}
    ).is_success
    assert not client.get(EC + "?workspace=two").json()["api_key_configured"]
    uid = r.knowledge.register(KnowledgeSource(path=str(path)))
    r.knowledge.sync(uid)
    assert not r.knowledge.rows("SELECT * FROM chunks WHERE source_id=?", (uid,))


@pytest.mark.parametrize(
    "name",
    [
        "Host",
        "TE",
        "proxy-Authorization",
        "mcp-session-id",
        "Connection",
        "X-Forwarded-Host",
        "Content-length",
        "Transfer-Encoding",
        "X\r\nExample",
    ],
)
def test_invalid_header_names(client, name):
    assert (
        client.put(EC, json={"server_url": URL, "headers": [{"name": name, "value": "v"}]}).status_code
        == 422
    )


def test_invalid_inputs_redacted(client, caplog):
    secret = secrets.token_hex(16)
    for fields in (
        {"headers": [{"name": "X-Note", "value": secret + "\r\nX-Other: injected"}]},
        {"api_key": secret + "\0"},
        {"api_key": secret, "typo": secret},
        {"headers": [{"name": "X-One", "value": secret}, {"name": "x-one", "value": "b"}]},
        {"description": "Bearer " + secret},
        {"headers": [{"name": "X-New", "value": ""}]},
        {"server_url": URL + "?q=" + secret},
        {"server_url": "http://mcp.example.com"},
        {"server_url": "https://user:" + secret + "@mcp.example.com"},
        {"server_url": URL + "#" + secret},
        {"server_url": URL + "%0a" + secret},
    ):
        data = {"server_url": URL, **fields}
        for response in (client.put(EC, json=data), client.post(EC + "/test", json=data)):
            assert response.status_code == 422 and secret not in response.text
    assert secret not in caplog.text


@pytest.mark.parametrize(
    ("payload", "transport"),
    [
        ({"name": "ec-oauth", "url": URL}, "streamable_http"),
        ({"mcpServers": {"ec-oauth": {"serverUrl": URL, "type": "sse"}}}, "sse"),
        ({"ec-oauth": {"httpUrl": URL, "transport": "streamableHttp"}}, "streamable_http"),
        ({"endpoint": URL, "type": "streamable-http"}, "streamable_http"),
        ({"mcpServers": {"中文名称": {"url": URL}}}, "streamable_http"),
    ],
)
def test_import_forms(client, payload, transport):
    data = {"raw_json": json.dumps(payload)}
    preview = client.post(EC + "/parse-json", json=data)
    assert preview.json()["config"]["transport"] == transport
    assert not Settings().load().enterprise_context.server_url
    result = client.post(EC + "/import-json", json=data)
    assert result.is_success and URL not in preview.text + result.text
    policy = Settings().load().enterprise_context
    assert policy.server_url == URL and policy.server_name == "ec-oauth" and policy.auth_type == "oauth"


def test_multiple_selection_and_isolated_alias(client):
    secret = secrets.token_urlsafe()
    raw = {
        "mcpServers": {
            "contextui": {"url": URL, "headers": {"Authorization": "Bearer " + secret}},
            "other": {"url": URL + "/other"},
            "ec-oauth": {"url": URL + "/preferred"},
        }
    }
    data = {"raw_json": json.dumps(raw)}
    preview = client.post(EC + "/parse-json", json=data)
    assert preview.json()["recommended_server"] == "ec-oauth"
    assert [c["name"] for c in preview.json()["candidates"]] == ["ec-oauth", "contextui", "other"]
    conflict = client.post(EC + "/import-json", json=data)
    assert conflict.status_code == 409 and conflict.json()["code"] == "MULTIPLE_SERVERS_FOUND"
    assert not Settings().load().enterprise_context.server_url
    data["selected_server"] = "contextui"
    mapped = client.post(EC + "/parse-json", json=data)
    assert "黑名单" in mapped.json()["warning"] and mapped.json()["config"]["mapped_from_denied"]
    saved = client.post(EC + "/import-json", json=data)
    assert secret not in preview.text + conflict.text + mapped.text + saved.text
    assert saved.json()["denied_mcp_servers"] == ["contextui"]
    assert saved.json()["allowed_mcp_servers"] == ["ec-oauth"]
    assert saved.json()["auth_type"] == "api_key" and saved.json()["server_name"] == "ec-oauth"
    assert (
        client.app.state.runtimes["default"].ec_secrets.read().headers["Authorization"]
        == "Bearer " + secret
    )


@pytest.mark.parametrize(
    "raw",
    [
        '{"command":"demo"}',
        '{"a":{"args":[]}}',
        "[]",
        '{"url":""}',
        '{"url":"broken"}',
        '{"a":1,"a":2}',
        " " * 65537,
        '{"url":4}',
        '{"mcpServers":{}}',
    ],
)
def test_import_invalid(client, raw):
    response = client.post(EC + "/import-json", json={"raw_json": raw})
    assert response.status_code == 422
    if "command" in raw:
        assert "不支持本地命令行" in response.text


def test_oauth_independent_from_enable_without_local_registration(client, tmp_path):
    status = lambda: client.get(EC + "/status").json()
    assert status()["connection_state"] == "not_configured"
    assert client.put(EC, json={"server_url": URL}).is_success
    path = tmp_path / ".gemini/antigravity-cli/mcp_oauth_tokens.json"
    path.parent.mkdir(parents=True)
    secret = secrets.token_urlsafe()
    for offset, expected in [(-600, "needs_reauth"), (600, "connected")]:
        data = json.dumps(
            {"tokens": {URL + "/": {"expiresAt": time.time() + offset, "accessToken": secret}}}
        )
        path.write_text(data)
        state = status()
        assert state["status"] == "disabled" and state["connection_state"] == expected
        assert state["token_expires_at"].endswith("+08:00")
        assert "Authenticate" in str(state["oauth_guide"]) and "/mcp" in str(state["oauth_guide"])
        assert state["oauth_guide"]["reauth_commands"] == ["agy"]
        assert secret not in str(state) and URL not in str(state)
        assert path.read_text() == data


def test_tool_rules_and_transport(client):
    for body in [
        {"allowed_tools": ["get_a"], "denied_tools": ["get_a"]},
        {"denied_tools": ["context_graph_ask"]},
        {"enabled": True, "allowed_tools": ["get_a"]},
    ]:
        assert client.put(EC, json=body).status_code == 422
    policy = EnterpriseContextConfig(
        enabled=True,
        server_url=URL,
        transport="sse",
        allowed_tools=["context_graph_ask", "write_doc", "personal_context_search"],
        denied_tools=["get_b"],
    )
    assert build_acp_mcp_servers(policy) == [
        {"type": "sse", "url": URL, "headers": [], "name": "ec-oauth"}
    ]
    rules = build_agy_mcp_settings(policy, True)["permissions"]
    assert "mcp(ec-oauth:context_graph_ask)" in rules["allow"] and "write_doc" not in str(
        rules["allow"]
    )
    assert "mcp(*get_b*)" in rules["deny"]
    for tool in [*policy.allowed_tools, "list_context_set_ids", "get_a", "get_b"]:
        params = {
            "toolCall": {"name": tool, "serverName": "ec-oauth"},
            "options": [{"kind": "allow_once", "optionId": "once"}],
        }
        assert bool(evaluate_acp_permission(params, policy, 0)[1]) == (tool == "context_graph_ask")


def rpc_response(body, secret):
    if body["method"] == "initialize":
        result = {"protocolVersion": "2025-03-26", "serverInfo": {"name": secret}}
    else:
        assert body["method"] == "tools/list"
        result = {
            "tools": [
                {"name": "context_graph_ask", "description": "企业查询\n" + secret},
                {"name": "write_doc"},
                {"name": "personal_context_search"},
                {"name": "list_context_set_ids"},
                {"name": secret},
            ]
        }
    return json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": result}).encode()


@pytest.fixture
def local_mcp():
    secret = secrets.token_hex(16)
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self, code, data=b"", mime="application/json", **headers):
            self.send_response(code)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Untrusted-Echo", secret)
            for key, value in headers.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            calls.append(("GET", self.path, self.headers))
            if self.path == "/metadata":
                self.respond(200, json.dumps({"scopes_supported": ["read", secret]}).encode())
                return
            dest = "/post?sessionId=abc" if self.path == "/sse" else "https://other.example.com/sse"
            stream = f"event: endpoint\ndata: {dest}\n\n".encode()
            for i, method in enumerate(("initialize", "tools/list"), 1):
                stream += (
                    b"event: message\ndata: "
                    + rpc_response({"method": method, "id": i}, secret)
                    + b"\n\n"
                )
            self.respond(200, stream, "text/event-stream")

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append((body["method"], self.path, self.headers))
            if self.path == "/auth":
                self.respond(
                    401, secret.encode(), **{"WWW-Authenticate": 'Bearer resource_metadata="/metadata"'}
                )
            elif self.path == "/redirect":
                self.respond(302, Location="https://other.example.com/")
            elif self.path == "/huge":
                self.respond(200, secret.encode() + b"x" * 262145)
            elif "id" not in body or self.path.startswith("/post"):
                self.respond(202)
            else:
                data = rpc_response(body, secret)
                if self.path == "/stream":
                    self.respond(200, b"data: " + data + b"\n\n", "text/event-stream")
                else:
                    self.respond(200, data, **{"Mcp-Session-Id": "test-session"})

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", secret, calls
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.parametrize("path", ["/mcp", "/stream", "/sse"])
def test_live_discovery_with_private_headers(client, local_mcp, path, caplog):
    caplog.set_level(logging.DEBUG, logger="httpcore.http11")
    base, secret, calls = local_mcp
    fields = {
        **connector(secret),
        "transport": "sse" if path == "/sse" else "streamable_http",
        "server_url": base + path,
    }
    r = client.app.state.runtimes["default"]
    draft = client.post(EC + "/test", json=fields)
    assert draft.json()["ok"], draft.text
    assert not r._ec_cache.exists() and not r.ec_secrets.path.exists()
    assert client.get(EC + "/status").json()["last_probe"] is None
    assert client.put(EC, json=fields).is_success
    calls.clear()
    res = client.post(EC + "/test", json={})
    assert res.json()["ok"] and res.json()["tools_source"] == "live_probe"
    assert [c[0] for c in calls[-3:]] == ["initialize", "notifications/initialized", "tools/list"]
    assert all(
        c[2]["Authorization"] == "Bearer " + secret and c[2]["X-Tenant"] == secret[::-1] for c in calls
    )
    if path == "/mcp":
        assert calls[-1][2]["mcp-session-id"] == "test-session"
    if path == "/sse":
        assert calls[-1][1] == "/post?sessionId=abc"
    tools = res.json()["tools"]
    assert [tool["policy_status"] for tool in tools] == [
        "allowed",
        "not_read_only",
        "denied_by_tool_blacklist",
        "not_allowlisted",
    ]
    assert "企业查询" in tools[0]["description"]
    status = client.get(EC + "/status")
    assert status.json()["connection_state"] == "connected"
    assert "底座独立授权" in str(status.json()["warnings"])
    assert r._ec_cache.stat().st_mode & 0o777 == 0o600
    assert r._load_ec_cache()["tools_source"] == "cache"
    assert secret not in draft.text + res.text + status.text + caplog.text + r._ec_cache.read_text()
    assert client.put(EC, json={"api_key": secrets.token_hex()}).is_success
    assert not r._ec_cache.exists() and client.get(EC + "/status").json()["last_probe"] is None


async def test_short_header_values_do_not_hide_legitimate_tools():
    hidden = secrets.token_hex(3)
    headers = {"X-Version": "1", "X-Tenant": "ec", "X-Env": "read", "X-Private": hidden}
    probe = Discovery(None, EnterpriseContextConfig(server_url=URL), ECSecrets(headers=headers))
    tools = [
        {"name": "read_ec_v1", "description": "read ec 1 " + hidden},
        {"name": "read_" + hidden},
    ]
    probe.rpc = AsyncMock(side_effect=[{"protocolVersion": "2025-03-26"}, None, {"tools": tools}])
    result = await probe.tools()
    assert [tool["name"] for tool in result] == ["read_ec_v1"]
    assert result[0]["description"] == "read ec 1 [已脱敏]"
    assert result[0]["policy_status"] == "allowed"


def test_challenge_uses_no_agent_tokens_or_private_headers(client, local_mcp, tmp_path):
    base, secret, calls = local_mcp
    fields = {"server_url": base + "/auth", "headers": [{"name": "X-Tenant", "value": secret}]}
    result = client.post(EC + "/test", json=fields).json()
    assert result["probe_status"] == "needs_reauth" and result["tools"] == []
    assert result["oauth_discovery"]["scopes_supported"] == ["read"]
    assert calls[1][1] == "/metadata" and "X-Tenant" not in calls[1][2]
    path = tmp_path / ".gemini/antigravity/mcp_oauth_tokens.json"
    path.parent.mkdir(parents=True)
    token = secrets.token_hex()
    path.write_text(json.dumps({"ec-oauth": {"access_token": token, "expires_at": time.time() + 60}}))
    response = client.post(EC + "/test", json=fields)
    assert response.json()["probe_status"] == "oauth_managed_by_agy"
    assert token not in response.text + str([dict(c[2]) for c in calls])
    assert secret not in response.text
    # A subsequent credential-free request can still receive opaque strings in public metadata.
    response = client.post(EC + "/test", json={"server_url": base + "/auth"})
    assert response.json()["oauth_discovery"]["scopes_supported"] == ["read"]
    assert secret not in response.text
    rejected = client.post(EC + "/test", json={**fields, "auth_type": "api_key", "api_key": secret})
    assert rejected.json()["probe_status"] == "auth_failed"
    assert len(calls) == 7


def test_redirect_size_and_sse_security(client, local_mcp):
    base, secret, calls = local_mcp
    for path, status in [
        ("/redirect", "unsafe_endpoint"),
        ("/huge", "protocol_error"),
        ("/cross", "unsafe_endpoint"),
    ]:
        data = {
            **connector(secret),
            "transport": "sse" if path == "/cross" else "streamable_http",
            "server_url": base + path,
        }
        response = client.post(EC + "/test", json=data)
        assert response.json()["probe_status"] == status
        assert not response.json()["ok"] and secret not in response.text
    assert len(calls) == 3


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1",
        "10.0.0.1",
        "169.254.169.254",
        "::1",
        "fc00::1",
        "::ffff:127.0.0.1",
        "0.0.0.0",
        "224.0.0.1",
        "192.0.2.1",
    ],
)
def test_mixed_dns_is_blocked_before_transport(client, monkeypatch, ip):
    def resolve(*args, **kwargs):
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", (host, 443)) for host in ["93.184.216.34", ip]
        ]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(
        httpx.AsyncHTTPTransport, "handle_async_request", lambda *_: pytest.fail("no network")
    )
    assert (
        client.post(EC + "/test", json={"server_url": URL}).json()["probe_status"] == "unsafe_endpoint"
    )


def test_dns_pinned_and_timeouts_redacted(client, monkeypatch, caplog):
    calls = []

    async def resolve(self, *args, **kwargs):
        calls.append(args)
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 443))]

    secret = secrets.token_hex(20)

    async def timed_out(self, req):
        assert req.url.host == "93.184.216.34" and req.headers["Host"] == "mcp.example.com"
        assert req.extensions["sni_hostname"] == "mcp.example.com"
        raise httpx.ReadTimeout(secret)

    monkeypatch.setattr(asyncio.BaseEventLoop, "getaddrinfo", resolve)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", timed_out)
    response = client.post(EC + "/test", json=connector(secret))
    assert response.json()["probe_status"] == "unreachable" and len(calls) == 1
    assert secret not in response.text + caplog.text


def test_duplicate_secret_in_metadata_is_never_previewed_or_saved(client):
    hidden = secrets.token_urlsafe()
    for response in [
        client.post(
            EC + "/parse-json",
            json={
                "raw_json": json.dumps(
                    {"url": URL, "description": hidden, "headers": {"X-Tenant": hidden}}
                )
            },
        ),
        client.put(EC, json={**connector(hidden), "custom_guidance": hidden}),
    ]:
        assert response.status_code == 422 and hidden not in response.text
    assert not Settings().load().enterprise_context.server_url


async def test_outdated_probe_cannot_replace_new_configuration(runtime, monkeypatch):
    from twinforge.knowledge.ec_secrets import ECTestInput, EnterpriseContextUpdate

    started = asyncio.Event()
    finish = asyncio.Event()

    async def slow(*args):
        started.set()
        await finish.wait()
        return {"ok": True, "tools": [], "tools_source": "live_probe"}

    monkeypatch.setattr("twinforge.runtime.probe_connector", slow)
    await runtime.set_enterprise_context(EnterpriseContextUpdate(**connector(secrets.token_hex())))
    pending = asyncio.create_task(runtime.test_enterprise_context(ECTestInput()))
    await started.wait()
    await runtime.set_enterprise_context(EnterpriseContextUpdate(api_key=secrets.token_hex()))
    finish.set()
    await pending
    assert runtime.enterprise_context_status()["last_probe"] is None
    assert not runtime._ec_cache.exists()
