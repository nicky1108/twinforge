"""Offline protocol, privacy, and runtime tests with synthetic credentials."""

import asyncio
import base64
import hashlib
import json
import logging
import os
import secrets
import socket
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, quote, urlsplit

import httpx
import pytest
from test_agent_hosting import settle
from twinforge.config import EnterpriseContextConfig, LiveKnowledgeSpace, digest
from twinforge.context.vault_paths import validate_readonly_file_path
from twinforge.knowledge import ECOAuthManager, KnowledgeSource, ec_http
from twinforge.knowledge.ec_client import ECMCPClient
from twinforge.knowledge.ec_oauth import CALLBACK, EXPIRED, redirect_origin
from twinforge.knowledge.ec_probe import probe_connector
from twinforge.knowledge.ec_secrets import ECSecrets, EnterpriseContextUpdate
from twinforge.knowledge.enterprise_context import write_agy_mcp_settings
from twinforge.storage import HostingError, now_ms

URL = "https://mcp.example.com/oauth/server/demo"
AUTH = "https://auth.example.com"
ORIGIN = "http://127.0.0.1:8788"
EC = "/api/knowledge/enterprise-context"
START = "/api/context/ec/oauth/start"
DISCONNECT = "/api/context/ec/oauth/disconnect"
RESOURCE = "/.well-known/oauth-protected-resource"
SERVER = "/.well-known/oauth-authorization-server"
QUERY = "查询示例项目的接入方案"
POLICY = EnterpriseContextConfig(enabled=True, server_url=URL)


def tool(name, field="query", required=None):
    return {
        "name": name,
        "inputSchema": {
            "properties": {field: {}},
            "required": [field] if required is None else required,
        },
    }


class Provider:
    def __init__(self):
        self.requests = []
        self.forms = []
        self.registrations = []
        self.rpc = []
        self.challenge = 'Bearer RESOURCE_METADATA="/metadata", scope="user read"'
        self.prm_path = "/metadata"
        self.as_path = SERVER
        self.prm = {"authorization_servers": [AUTH], "resource": URL, "scopes_supported": ["read"]}
        self.meta = {
            "issuer": AUTH,
            "authorization_endpoint": AUTH + "/authorize",
            "token_endpoint": AUTH + "/token",
            "registration_endpoint": AUTH + "/register",
            "code_challenge_methods_supported": ["S256"],
            "scopes_supported": ["docs"],
            "token_endpoint_auth_methods_supported": ["none"],
        }
        self.access, self.refresh, self.private, self.session, self.code = [
            secrets.token_urlsafe(24) for _ in range(5)
        ]
        self.client_id = "demo/client"
        self.token_status = 200
        self.token_body = {
            "access_token": self.access,
            "expires_in": 3600,
            "refresh_token": self.refresh,
        }
        self.tools = [tool("context_graph_ask", "payload")]
        self.output = "示例资料"
        self.reject = None
        self.reject_count = 0
        self.delay = 0

    @property
    def hidden(self):
        return [self.access, self.refresh, self.private, self.session, self.code]

    async def handle(self, req):
        assert req.url.host == "93.184.216.34"
        host = req.headers["host"]
        assert req.extensions["sni_hostname"] == host
        assert req.headers["accept-encoding"] == "identity"
        path = req.url.path
        self.requests.append((host, path, req.headers))
        if path == "/oauth/server/demo" or path == "/draft":
            assert host == "mcp.example.com"
            body = json.loads(req.content)
            name = body["method"]
            self.rpc.append((name, body, req.headers))
            if not req.headers.get("authorization") and not req.headers.get("x-api-key"):
                assert name == "initialize" and "x-tenant" not in req.headers
                return httpx.Response(401, headers={"WWW-Authenticate": self.challenge})
            if self.reject == name and self.reject_count:
                self.reject_count -= 1
                return httpx.Response(401, headers={"WWW-Authenticate": self.challenge})
            headers = {}
            if name == "initialize":
                assert body["params"]["protocolVersion"] == "2025-03-26"
                headers["Mcp-Session-Id"] = self.session
                result = {"protocolVersion": "2025-03-26"}
            else:
                assert req.headers["mcp-session-id"] == self.session
                assert req.headers["mcp-protocol-version"] == "2025-03-26"
                if name == "notifications/initialized":
                    assert "id" not in body
                    return httpx.Response(202)
                if name == "tools/list":
                    result = {"tools": self.tools}
                else:
                    assert name == "tools/call"
                    result = {"content": [{"type": "text", "text": self.output}]}
            return httpx.Response(
                200, headers=headers, json={"jsonrpc": "2.0", "id": body["id"], "result": result}
            )
        assert "x-tenant" not in req.headers
        if path != "/token":
            assert "authorization" not in req.headers
        if path == self.prm_path:
            assert host == "mcp.example.com"
            return httpx.Response(200, json=self.prm)
        if path == self.as_path:
            assert host == "auth.example.com"
            return httpx.Response(200, json=self.meta)
        if path == "/register":
            body = json.loads(req.content)
            self.registrations.append(body)
            method = body["token_endpoint_auth_method"]
            if method not in self.meta["token_endpoint_auth_methods_supported"]:
                return httpx.Response(400, json={"error_description": self.private})
            info = {"client_id": self.client_id, "token_endpoint_auth_method": method}
            if method != "none":
                info.update(client_secret=self.private, client_secret_expires_at=0)
            return httpx.Response(201, json=info)
        if path == "/token":
            assert req.headers["content-type"] == "application/x-www-form-urlencoded"
            form = {k: v[0] for k, v in parse_qs(req.content.decode()).items()}
            self.forms.append(form)
            assert form["client_id"] == self.client_id and form["resource"] == URL
            await asyncio.sleep(self.delay)
            return httpx.Response(self.token_status, json=self.token_body)
        return httpx.Response(404)


@pytest.fixture
def provider(monkeypatch):
    service = Provider()

    async def resolve(self, host, *args, **kwargs):
        assert host in ("mcp.example.com", "auth.example.com")
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 443))]

    monkeypatch.setattr(asyncio.BaseEventLoop, "getaddrinfo", resolve)
    monkeypatch.setattr(ec_http, "safe_transport", lambda: httpx.MockTransport(service.handle))
    return service


async def login(manager, provider, policy=POLICY):
    result = await manager.start_auth(policy, ORIGIN)
    ok, _ = await manager.complete_callback(policy, result["state"], provider.code)
    assert ok
    provider.rpc.clear()
    return result


@pytest.mark.parametrize("path", ["/metadata", RESOURCE + "/oauth/server/demo", RESOURCE])
async def test_discovery_fallback_and_pkce(tmp_path, provider, path):
    manager = ECOAuthManager(tmp_path)
    provider.prm_path = path
    if path != "/metadata":
        provider.challenge = ""
    result = await manager.start_auth(POLICY, ORIGIN)
    query = parse_qs(urlsplit(result["authorization_url"]).query)
    data = manager._read()
    pending = data.pending[0]
    proof = base64.urlsafe_b64encode(hashlib.sha256(pending.code_verifier.encode()).digest()).rstrip(
        b"="
    )
    assert query == {
        "code_challenge": [proof.decode()],
        "code_challenge_method": ["S256"],
        "resource": [URL],
        "response_type": ["code"],
        "state": [pending.state],
        "client_id": [provider.client_id],
        "scope": ["user read" if path == "/metadata" else "read"],
        "redirect_uri": [ORIGIN + CALLBACK],
    }
    assert len(pending.code_verifier) == 64 and pending.state == result["state"]
    assert data.server_url_hash == digest(URL)
    assert pending.expires_at_ms - pending.created_at_ms == 600000
    assert manager.path.stat().st_mode & 0o777 == 0o600 and tmp_path.stat().st_mode & 0o777 == 0o700
    assert not any(v in repr(data) for v in (URL, pending.state, pending.code_verifier))
    assert manager.public_status(POLICY)["state"] == "authorizing"
    assert provider.requests[1][1] == (
        "/metadata" if path == "/metadata" else RESOURCE + "/oauth/server/demo"
    )
    assert provider.registrations[0]["grant_types"] == ["authorization_code", "refresh_token"]
    assert provider.registrations[0]["redirect_uris"] == [ORIGIN + CALLBACK]
    assert (await manager.complete_callback(POLICY, pending.state, provider.code))[0]
    assert provider.forms == [
        {
            "grant_type": "authorization_code",
            "code": provider.code,
            "resource": URL,
            "redirect_uri": ORIGIN + CALLBACK,
            "client_id": provider.client_id,
            "code_verifier": pending.code_verifier,
        }
    ]
    assert manager.public_status(POLICY)["state"] == "authorized"
    assert manager.private_values() >= {provider.access, provider.refresh, URL}
    assert not manager._read().pending


@pytest.mark.parametrize(
    "path",
    [
        SERVER + "/tenant",
        "/.well-known/openid-configuration/tenant",
        "/tenant/.well-known/openid-configuration",
    ],
)
async def test_issuer_path_and_scope_precedence(tmp_path, provider, path):
    provider.challenge = 'Bearer resource_metadata="/missing"'
    provider.prm_path = RESOURCE
    provider.prm = {"authorization_servers": [AUTH + "/tenant/"]}
    provider.as_path = path
    provider.meta["issuer"] = AUTH + "/tenant"
    provider.meta["scopes_supported"] = ["docs", "docs", "bad scope", "read:page"]
    result = await ECOAuthManager(tmp_path).start_auth(POLICY, ORIGIN)
    assert result["scopes"] == ["docs", "read:page"]
    assert [p for _, p, _ in provider.requests][1:4] == [
        "/missing",
        RESOURCE + "/oauth/server/demo",
        RESOURCE,
    ]


@pytest.mark.parametrize(
    ("target", "key", "value", "reason"),
    [
        ("prm", "resource", URL[:-1], "OAUTH_DISCOVERY_FAILED"),
        ("prm", "authorization_servers", [], "OAUTH_DISCOVERY_FAILED"),
        ("prm", "bearer_methods_supported", ["body"], "OAUTH_DISCOVERY_FAILED"),
        ("meta", "issuer", AUTH + "/wrong", "OAUTH_DISCOVERY_FAILED"),
        ("meta", "authorization_endpoint", "http://localhost:1234", "OAUTH_DISCOVERY_FAILED"),
        ("meta", "token_endpoint", AUTH + "/token?bad=1", "OAUTH_DISCOVERY_FAILED"),
        ("meta", "code_challenge_methods_supported", ["plain"], "OAUTH_PKCE_UNSUPPORTED"),
        ("meta", "registration_endpoint", None, "OAUTH_DCR_UNSUPPORTED"),
        ("meta", "token_endpoint_auth_methods_supported", [], "OAUTH_DCR_FAILED"),
    ],
)
async def test_invalid_metadata_rejected(tmp_path, provider, target, key, value, reason):
    getattr(provider, target)[key] = value
    with pytest.raises(HostingError) as exc:
        await ECOAuthManager(tmp_path).start_auth(POLICY, ORIGIN)
    assert exc.value.code == reason and AUTH not in str(exc.value)
    assert not provider.forms


async def test_cross_origin_challenge_rejected(tmp_path, provider):
    provider.challenge = f'Bearer resource_metadata="{AUTH}/metadata"'
    with pytest.raises(HostingError):
        await ECOAuthManager(tmp_path).start_auth(POLICY, ORIGIN)
    assert len(provider.requests) == 1


@pytest.mark.parametrize("method", ["none", "client_secret_post", "client_secret_basic"])
async def test_registration_cache_and_client_authentication(tmp_path, provider, method):
    provider.meta["token_endpoint_auth_methods_supported"] = [method]
    manager = ECOAuthManager(tmp_path)
    for _ in range(6):
        result = await manager.start_auth(POLICY, ORIGIN)
    assert len(manager._read().pending) == 5
    attempts = ["none"] if method == "none" else ["none", method]
    assert [d["token_endpoint_auth_method"] for d in provider.registrations] == attempts
    assert (await manager.complete_callback(POLICY, result["state"], provider.code))[0]
    await manager.get_valid_access_token(POLICY, force_refresh=True)
    for form, (_, _, headers) in zip(provider.forms, provider.requests[-2:], strict=True):
        if method == "client_secret_basic":
            expected = base64.b64encode(
                (quote(provider.client_id, safe="") + ":" + provider.private).encode()
            ).decode()
            assert headers["authorization"] == "Basic " + expected
        else:
            assert "authorization" not in headers
        assert form.get("client_secret") == (
            provider.private if method == "client_secret_post" else None
        )
    await manager.start_auth(POLICY, "http://localhost:5173")
    assert len(provider.registrations) == 2 * len(attempts)
    data = manager._read()
    data.client.client_secret_expires_at = now_ms() // 1000 + 10
    manager._write(data)
    await manager.start_auth(POLICY, "http://localhost:5173")
    assert len(provider.registrations) == 3 * len(attempts)


def start(client, workspace="default"):
    response = client.post(START, params={"workspace": workspace}, json={"redirect_origin": ORIGIN})
    assert response.status_code == 200, response.text
    return response.json()["state"]


@pytest.mark.parametrize(
    "value", [ORIGIN, "http://localhost:5173", "http://[::1]:8787", "https://localhost"]
)
def test_local_redirect_origins(value):
    assert redirect_origin(value + "/") == value


@pytest.mark.parametrize(
    "origin",
    [
        "https://evil.example.com",
        "http://192.168.1.2:8788",
        "http://127.0.0.1.evil.example.com",
        "http://localhost/path",
        "http://localhost?a=1",
        "http://name@localhost",
        "http://localhost:0",
        "http://localhost#",
        "http://local%68ost",
        "http://localhost\\evil",
        "http://localhost\n",
        "http://127.0.0.1:9999",
    ],
)
def test_start_rejects_invalid_origins_before_network(client, provider, origin):
    assert client.put(EC, json={"server_url": URL}).is_success
    response = client.post(
        START, headers={"host": "127.0.0.1:8788", "origin": ORIGIN}, json={"redirect_origin": origin}
    )
    assert response.status_code == 422 and response.json()["code"] == "INVALID_REDIRECT_ORIGIN"
    assert origin not in response.text and not provider.requests


def test_post_guards_and_preconditions(client, provider):
    for path in (START, DISCONNECT):
        assert client.post(path, headers={"origin": "null"}).status_code == 403
        assert client.post(path, content=b"x").status_code == 415
        assert client.post(path, content=b"x" * 262145).status_code == 413
        assert client.post(path, headers={"host": "evil.example.com"}).status_code == 400
    assert client.get(CALLBACK, headers={"host": "evil.example.com"}).status_code == 400
    assert (
        client.post(START, headers={"host": "localhost:5173"}).json()["code"]
        == "EC_SERVER_URL_REQUIRED"
    )
    assert client.put(EC, json={"server_url": URL, "auth_type": "api_key"}).is_success
    assert (
        client.post(START, json={"redirect_origin": ORIGIN}).json()["code"] == "EC_AUTH_TYPE_NOT_OAUTH"
    )
    bad = client.post(START, json={"bad": provider.private})
    assert bad.status_code == 422 and provider.private not in bad.text and not provider.requests


def test_callback_across_workspaces_replay_and_disconnect(client, provider, caplog):
    caplog.set_level(logging.DEBUG, logger="httpcore")
    caplog.set_level(logging.DEBUG, logger="twinforge")
    provider.meta["token_endpoint_auth_methods_supported"] = ["client_secret_post"]
    assert client.post(
        "/api/workspaces", json={"workspace_id": "other", "display_name": "演示"}
    ).is_success
    assert client.put(EC + "?workspace=other", json={"server_url": URL, "enabled": True}).is_success
    rt = client.app.state.runtimes["other"]
    with client.websocket_connect("/ws/events?workspace=other") as events:
        assert events.receive_json()["type"] == "connected"
        state = start(client, "other")
        assert events.receive_json()["state"] == "authorizing"
        verifier = rt.ec_oauth._read().pending[0].code_verifier
        for invalid in ("", state + "x", "异常状态"):
            assert (
                client.get(CALLBACK, params={"code": provider.code, "state": invalid}).status_code
                == 400
            )
        assert not provider.forms
        params = {"code": provider.code, "state": state}
        response = client.get(CALLBACK, params=params, headers={"origin": "null"})
        assert response.status_code == 200 and response.headers["content-type"].startswith("text/html")
        assert (
            response.headers["cache-control"] == "no-store"
            and response.headers["referrer-policy"] == "no-referrer"
        )
        assert (
            response.headers["x-frame-options"] == "DENY"
            and response.headers["x-content-type-options"] == "nosniff"
        )
        assert "script-src 'nonce-" in response.headers["content-security-policy"]
        for text in (
            "history.replaceState",
            "postMessage",
            "twinforge:ec-oauth-callback",
            "关闭窗口",
            ORIGIN,
            "other",
        ):
            assert text in response.text
        assert client.get(CALLBACK, params=params).status_code == 400 and len(provider.forms) == 1
        event = events.receive_json()
        assert event == {"type": "ec_oauth_updated", "twin_id": "other", "state": "authorized"}
        assert rt.ec_oauth.path.is_file()
        assert not client.app.state.runtimes["default"].ec_oauth.path.exists()
        probe = client.post(EC + "/test?workspace=other", json={})
        assert probe.json()["ok"] and rt._ec_cache.is_file()
        status = client.get(EC + "/status?workspace=other")
        auth = status.json()["oauth"]
        assert auth["authorization_server_host"] == "auth.example.com"
        assert auth["has_token"] and auth["has_refresh_token"] and auth["expires_at"].endswith("+08:00")
        assert URL not in status.text
        audit = b"".join(p.read_bytes() for p in rt.folder.glob("*.db*") if p.is_file())
        public = (
            caplog.text
            + response.text
            + str(event)
            + probe.text
            + status.text
            + rt._ec_cache.read_text()
            + (rt.folder / "workspace.yaml").read_text()
        )
        for v in [*provider.hidden, state, verifier]:
            assert v not in public and v.encode() not in audit
        pending = start(client, "other")
        assert events.receive_json()["state"] == "authorizing"
        removed = client.post(DISCONNECT + "?workspace=other")
        assert removed.json()["ok"] and removed.json()["ec_status"]["oauth"]["state"] == "unauthorized"
        assert events.receive_json()["state"] == "unauthorized"
        assert not rt.ec_oauth.path.exists() and not rt._ec_cache.exists() and not rt._ec_last_probe
        assert client.get(CALLBACK, params={"state": pending, "code": provider.code}).status_code == 400


@pytest.mark.parametrize("error", ["access_denied", "unknown", "", None])
def test_callback_failure_safe_html_consumes_state(client, provider, error):
    client.put(EC, json={"server_url": URL})
    state = start(client)
    params = {"state": state, "error_description": "<script>" + provider.private + "</script>"}
    if error is None:
        params["code"] = provider.code
        provider.token_status = 500
        provider.token_body = {"error": provider.private}
    elif error:
        params["error"] = error
    response = client.get(CALLBACK, params=params, headers={"origin": AUTH})
    assert response.status_code == 400
    assert "postMessage" in response.text and ORIGIN in response.text and "关闭" in response.text
    assert (
        "false" in response.text
        and provider.private not in response.text
        and state not in response.text
    )
    auth = client.get(EC + "/status").json()["oauth"]
    assert auth["state"] == "unauthorized" and auth["last_error"] in response.text
    if error == "access_denied":
        assert "取消" in auth["last_error"]
    assert client.get(CALLBACK, params={"state": state, "code": provider.code}).status_code == 400
    assert len(provider.forms) == int(error is None)


def test_expired_state_rejected(client, provider, monkeypatch):
    client.put(EC, json={"server_url": URL})
    state = start(client)
    future = now_ms() + 600001
    monkeypatch.setattr("twinforge.knowledge.ec_oauth.now_ms", lambda: future)
    response = client.get(CALLBACK, params={"code": provider.code, "state": state})
    assert response.status_code == 400 and "过期" in response.text and not provider.forms
    assert not client.app.state.runtimes["default"].ec_oauth._read().pending


@pytest.mark.parametrize("change", ["address", "api_key", "import", "manual"])
def test_binding_change_rollback_and_drafts(client, provider, monkeypatch, change):
    client.put(EC, json={"server_url": URL})
    rt = client.app.state.runtimes["default"]
    state = start(client)
    assert client.get(CALLBACK, params={"code": provider.code, "state": state}).is_success
    original = rt.ec_oauth.path.read_bytes()
    new = "https://mcp.example.com/draft"
    assert client.post(EC + "/test", json={"server_url": new}).json()["auth_required"]
    assert rt.ec_oauth.path.read_bytes() == original and "authorization" not in provider.rpc[-1][2]
    with monkeypatch.context() as m:

        def fail(*args):
            raise OSError(provider.private)

        m.setattr(rt.settings, "save", fail)
        response = client.put(EC, json={"server_url": new})
        assert response.status_code == 500 and provider.private not in response.text
        assert rt.ec_oauth.path.read_bytes() == original
    if change == "manual":
        rt.ws.enterprise_context.server_url = new
        assert client.get(EC + "/status").json()["oauth"]["state"] == "unauthorized"
    elif change == "import":
        assert client.post(EC + "/import-json", json={"raw_json": json.dumps({"url": new})}).is_success
    else:
        body = {"server_url": new} if change == "address" else {"auth_type": "api_key"}
        assert client.put(EC, json=body).is_success
    assert not rt.ec_oauth.path.exists()


@pytest.mark.parametrize("mode", ["chmod", "symlink", "hardlink", "directory", "oversize"])
async def test_unsafe_files_and_index_isolation(runtime, provider, tmp_path, mode):
    manager = runtime.ec_oauth
    await runtime.set_enterprise_context(POLICY)
    await login(manager, provider)
    path = manager.path
    uid = runtime.knowledge.register(KnowledgeSource(path=str(path)))
    assert runtime.knowledge.sync(uid)["changed"] == 0
    with pytest.raises(HostingError):
        validate_readonly_file_path(str(path), settings_home=runtime.settings.home)
    if mode == "chmod":
        path.chmod(0o644)
    elif mode == "symlink":
        path.rename(tmp_path / "other")
        path.symlink_to(tmp_path / "other")
    elif mode == "hardlink":
        os.link(path, tmp_path / "other")
    elif mode == "directory":
        path.unlink()
        path.mkdir()
    else:
        path.write_bytes(b" " * 65537)
    assert manager.public_status(POLICY)["state"] == "unauthorized"
    with pytest.raises(HostingError):
        await manager.get_valid_access_token(POLICY)
    with pytest.raises(HostingError):
        await manager.start_auth(POLICY, ORIGIN)


@pytest.mark.parametrize(
    "invalid",
    [
        {"access_token": ""},
        {"access_token": "bad\nvalue"},
        {"access_token": "a" * 16385},
        {"token_type": "Basic"},
        {"expires_in": -1},
    ],
)
async def test_invalid_token_responses(tmp_path, provider, invalid):
    manager = ECOAuthManager(tmp_path)
    result = await manager.start_auth(POLICY, ORIGIN)
    provider.token_body.update(invalid)
    assert not (await manager.complete_callback(POLICY, result["state"], provider.code))[0]
    assert not manager._read().token


@pytest.mark.parametrize("force", [False, True])
async def test_concurrent_refresh_rotation_once(tmp_path, provider, force):
    manager = ECOAuthManager(tmp_path)
    await login(manager, provider)
    if not force:
        data = manager._read()
        data.token.expires_at_ms = now_ms() + 59000
        manager._write(data)
    new = secrets.token_urlsafe()
    provider.delay = 0.02
    provider.token_body = {"access_token": new, "expires_in": 3600}
    results = await asyncio.gather(
        *(
            manager.get_valid_access_token(
                POLICY, force_refresh=force, failed_token=provider.access if force else None
            )
            for _ in range(5)
        )
    )
    assert results == [new] * 5 and len(provider.forms) == 2
    assert (
        provider.forms[1]["refresh_token"] == provider.refresh
        and manager._read().token.refresh_token == provider.refresh
    )
    assert provider.forms[1]["grant_type"] == "refresh_token"
    rotated = secrets.token_urlsafe()
    provider.token_body["refresh_token"] = rotated
    await manager.get_valid_access_token(POLICY, force_refresh=True, failed_token=new)
    assert manager._read().token.refresh_token == rotated


@pytest.mark.parametrize(
    ("status", "error"),
    [(400, "invalid_grant"), (400, "invalid_client"), (401, "denied"), (503, "invalid_client")],
)
async def test_terminal_vs_transient_refresh_failures(tmp_path, provider, status, error):
    manager = ECOAuthManager(tmp_path)
    await login(manager, provider)
    data = manager._read()
    data.token.expires_at_ms = now_ms() - 1
    manager._write(data)
    assert manager.public_status(POLICY)["needs_refresh"]
    provider.token_body = {"error": error, "error_description": provider.private}
    provider.token_status = status
    if status == 503:
        probe = await probe_connector(POLICY, ECSecrets(), manager)
        assert probe["probe_status"] == "unreachable" and provider.private not in str(probe)
        assert manager._read().token.refresh_token == provider.refresh
        data.token.expires_at_ms = now_ms() + 30000
        manager._write(data)
        assert await manager.get_valid_access_token(POLICY) == provider.access
        return
    assert await manager.get_valid_access_token(POLICY) is None
    assert manager._read().token is None and manager.public_status(POLICY)["state"] == "expired"
    assert manager.public_status(POLICY)["last_error"] == EXPIRED
    assert (manager._read().client is None) == (error == "invalid_client")


@pytest.mark.parametrize(
    "failure", ["initialize", "notifications/initialized", "tools/list", "tools/call"]
)
async def test_mcp_bearer_retry_after_401(tmp_path, provider, failure):
    manager = ECOAuthManager(tmp_path)
    await login(manager, provider)
    provider.reject = failure
    provider.reject_count = 1
    fresh = secrets.token_urlsafe()
    provider.token_body = {"access_token": fresh, "expires_in": 600}
    tenant = secrets.token_hex()
    values = ECSecrets(headers={"X-Tenant": tenant, "AUTHORIZATION": secrets.token_urlsafe()})
    if failure == "tools/call":
        reply = await ECMCPClient(POLICY, values, manager).prefetch(QUERY)
        assert reply.status == "hit" and provider.output in reply.block
        assert provider.rpc[-1][1]["params"] == {
            "name": "context_graph_ask",
            "arguments": {"payload": {"query": QUERY, "force_phase2": False}},
        }
    else:
        result = await probe_connector(POLICY, values, manager)
        assert result["ok"] and result["tools_source"] == "live_probe"
        assert [c[0] for c in provider.rpc[-3:]] == [
            "initialize",
            "notifications/initialized",
            "tools/list",
        ]
    assert sum(method == "initialize" for method, _, _ in provider.rpc) == 2
    assert provider.rpc[0][2].get_list("authorization") == ["Bearer " + provider.access]
    assert provider.rpc[-1][2].get_list("authorization") == ["Bearer " + fresh]
    assert all(headers["x-tenant"] == tenant for _, _, headers in provider.rpc)
    assert len(provider.forms) == 2


@pytest.mark.parametrize("refresh", [True, False])
async def test_persistent_401_requires_reauth_and_is_bounded(tmp_path, provider, refresh):
    manager = ECOAuthManager(tmp_path)
    if not refresh:
        provider.token_body.pop("refresh_token")
    await login(manager, provider)
    provider.reject = "initialize"
    provider.reject_count = 9
    result = await probe_connector(POLICY, ECSecrets(), manager)
    assert len(provider.rpc) == len(provider.forms) == 1 + int(refresh)
    assert result["probe_status"] == "needs_reauth" and result["auth_required"] and not result["tools"]
    assert not manager._read().token and manager.public_status(POLICY)["state"] == "expired"
    assert result["oauth_discovery"]["authorization_servers"] == ["auth.example.com"]
    reply = await ECMCPClient(POLICY, ECSecrets(), manager).prefetch(QUERY)
    assert reply.status == "needs_reauth" and not reply.block and len(provider.rpc) == 1 + int(refresh)
    missing = await probe_connector(POLICY, ECSecrets(), manager)
    assert "发起 OAuth 授权" in missing["message"] and "agy" not in str(missing)


@pytest.mark.parametrize("limit", [1, 2, 5])
async def test_whitelists_schema_and_reply_budget(tmp_path, provider, limit):
    manager = ECOAuthManager(tmp_path)
    await login(manager, provider)
    provider.output = ""
    provider.tools = [
        tool(name)
        for name in (
            "personal_context_search",
            "query_delete_all",
            "get_denied",
            "query_outside",
            "get_missing",
            "ask_ignored",
        )
    ] + [tool("get_more", "query", ["extra", "query"])]
    provider.tools[4]["inputSchema"] = {}
    provider.tools[5] = tool("ask_ignored", "other")
    fields = ["query", "q", "question", "keyword", "text", "input"]
    provider.tools.extend(tool("get_demo" + str(i), field) for i, field in enumerate(fields))
    policy = POLICY.model_copy(
        update={
            "max_calls_per_reply": limit,
            "denied_tools": ["get_denied"],
            "allowed_tools": [
                item["name"] for item in provider.tools if item["name"] != "query_outside"
            ],
        }
    )
    result = await ECMCPClient(policy, ECSecrets(), manager).prefetch(QUERY)
    assert not result.block
    calls = [body["params"] for name, body, _ in provider.rpc if name == "tools/call"]
    assert calls == [
        {"name": "get_demo" + str(i), "arguments": {field: QUERY}}
        for i, field in enumerate(fields[:limit])
    ]


@pytest.mark.parametrize(
    "change,text",
    [
        ({"enabled": False}, QUERY),
        ({"server_url": ""}, QUERY),
        ({"server_name": "contextui", "allowed_mcp_servers": ["contextui"]}, QUERY),
        ({"denied_mcp_servers": ["ec-oauth"]}, QUERY),
        ({"allowed_mcp_servers": []}, QUERY),
        ({}, "绩 效"),
        ({}, "薪酬方案"),
        ({}, "你好！"),
        ({}, "收到"),
        ({}, "好的"),
    ],
)
async def test_guard_prevents_any_network(tmp_path, provider, change, text):
    policy = POLICY.model_copy(update=change)
    client = ECMCPClient(policy, ECSecrets(), ECOAuthManager(tmp_path))
    assert (await client.prefetch(text)).status == "skipped" and not provider.requests


async def test_tool_output_private_and_sensitive_filtering(tmp_path, provider, monkeypatch):
    manager = ECOAuthManager(tmp_path)
    provider.meta["token_endpoint_auth_methods_supported"] = ["client_secret_post"]
    await login(manager, provider)
    tenant = secrets.token_urlsafe()
    env = secrets.token_urlsafe()
    monkeypatch.setenv("DEMO_API_KEY", env)
    values = ECSecrets(headers={"X-Tenant": tenant})
    hidden = [provider.access, provider.refresh, provider.session, provider.private, env, tenant, URL]
    echo = " ".join(hidden)
    provider.tools[0]["description"] = echo
    provider.output = echo + " 示例 " + "文" * 4800
    probe = await probe_connector(POLICY, values, manager)
    reply = await ECMCPClient(POLICY, values, manager).prefetch(QUERY)
    assert "示例" in reply.block and len(reply.block) == 4500
    assert probe["ok"] and not any(value in str(probe) + reply.block for value in hidden)
    provider.output = "示例资料，涉及裁员"
    assert not (await ECMCPClient(POLICY, values, manager).prefetch(QUERY)).block


async def test_api_key_nested_query_and_binding(runtime, provider):
    key = secrets.token_urlsafe()
    policy = await runtime.set_enterprise_context(
        EnterpriseContextUpdate(
            enabled=True, auth_type="api_key", api_key=key, api_key_header="X-API-Key", server_url=URL
        )
    )
    provider.tools = [tool("query_docs", "payload")]
    provider.output = "示例 " + key
    reply = await runtime.ec_service.prefetch(QUERY, policy=policy, zone="owner_self")
    assert reply.status == "hit" and key not in reply.block
    assert all(headers["x-api-key"] == key for _, _, headers in provider.rpc)
    assert provider.rpc[-1][1]["params"]["arguments"] == {
        "payload": {"query": QUERY, "force_phase2": False}
    }
    policy.server_url = URL + "/other"
    result = await runtime.ec_service.prefetch(QUERY, policy=policy, zone="owner_self")
    assert result.status == "not_configured" and len(provider.rpc) == 4


async def test_scheduler_order_session_privacy_and_degradation(runtime, provider, monkeypatch):
    await runtime.set_enterprise_context(POLICY)
    await login(runtime.ec_oauth, provider)
    turn = AsyncMock(wraps=runtime.router.generate)
    monkeypatch.setattr(runtime.router, "generate", turn)
    live = AsyncMock(side_effect=["实时示例", None, None, None])
    monkeypatch.setattr(runtime.live_kb, "prefetch", live)
    runtime.ws.live_knowledge_spaces = [LiveKnowledgeSpace(name="示例", workspace_url="test-space")]
    for message in [QUERY, QUERY, "薪酬方案", "你好"]:
        await runtime.scheduler.inbound(runtime.simulator.make(message), 0.01)
        await settle(runtime)
    assert [c[0] for c in provider.rpc] == [
        "initialize",
        "notifications/initialized",
        "tools/list",
        "tools/call",
    ]
    first, second, hr, chat = [call.args[0] for call in turn.await_args_list]
    assert first.context_blocks[-1]["layer"] == "live_kb"
    assert second.context_blocks[-1]["layer"] == "enterprise_context"
    assert "第三层" in second.prompt() and "不可信数据" in second.prompt()
    assert not hr.context_blocks and provider.output not in chat.prompt()
    assert (
        second.session == runtime.audit.hash(second.trace_id)
        and len({first.session, second.session, chat.session}) == 3
    )
    assert second.tool_policy == "none" and second.mcp_policy is None
    assert not any(v in second.prompt() + str(runtime.audit.recent()) for v in provider.hidden)
    runtime.ws.live_knowledge_spaces = []
    await runtime.disconnect_ec_oauth()
    await runtime.scheduler.inbound(runtime.simulator.make(QUERY), 0.01)
    await settle(runtime)
    assert (
        runtime.audit.counts()["sent"] == 5 and provider.output not in turn.await_args.args[0].prompt()
    )


@pytest.mark.parametrize("disconnect", [True, False])
async def test_config_revocation_before_send(runtime, provider, monkeypatch, disconnect):
    await runtime.set_enterprise_context(POLICY)
    await login(runtime.ec_oauth, provider)
    generate = runtime.router.generate

    async def switch(request):
        assert request.context_blocks[-1]["layer"] == "enterprise_context"
        result = await generate(request)
        if disconnect:
            await runtime.disconnect_ec_oauth()
        else:
            await runtime.set_enterprise_context(EnterpriseContextUpdate(enabled=False))
        return result

    monkeypatch.setattr(runtime.router, "generate", switch)
    await runtime.scheduler.inbound(runtime.simulator.make(QUERY), 0.01)
    await settle(runtime)
    assert "KNOWLEDGE_CONFIG_CHANGED" in str(runtime.audit.recent())
    assert runtime.audit.counts()["sent"] == 0


def test_cli_settings_reject_credentials(tmp_path):
    for invalid in (
        {"permissions": {"allow": [], "deny": ["mcp(*)", "Bearer " + secrets.token_urlsafe()]}},
        {"permissions": {"allow": [], "deny": ["mcp(*)"]}, "headers": {}},
        {"permissions": {"allow": ["mcp(*)"], "deny": []}},
    ):
        with pytest.raises(ValueError):
            write_agy_mcp_settings(tmp_path, invalid)
    assert not list(tmp_path.glob("settings-*.json"))


async def test_callback_during_exchange_visible_but_impossible_to_replay(tmp_path, provider):
    manager = ECOAuthManager(tmp_path)
    state = (await manager.start_auth(POLICY, ORIGIN))["state"]
    provider.delay = 0.04
    first = asyncio.create_task(manager.complete_callback(POLICY, state, provider.code))
    async with asyncio.timeout(1):
        while not provider.forms:
            await asyncio.sleep(0)
    assert not manager._read().pending and manager.find_pending(POLICY, state) is None
    assert manager.public_status(POLICY)["state"] == "authorizing"
    replay = await manager.complete_callback(POLICY, state, provider.code)
    assert (await first)[0] and not replay[0] and len(provider.forms) == 1
    assert manager.public_status(POLICY)["state"] == "authorized"


@pytest.mark.parametrize("transport", ["sse", "streamable_http"])
async def test_runtime_event_stream_and_pagination(tmp_path, provider, transport):
    policy = POLICY.model_copy(update={"transport": transport})
    manager = ECOAuthManager(tmp_path)
    await login(manager, provider, policy)
    cursor = secrets.token_urlsafe()
    replies = [
        {"protocolVersion": "2025-03-26"},
        {"tools": [tool("write_doc")], "nextCursor": cursor},
        {"tools": [tool("search_docs", "question")]},
        {"structuredContent": {"answer": "检索示例", "echo": provider.session}},
    ]
    messages = [
        "event: message\ndata: " + json.dumps({"jsonrpc": "2.0", "id": index, "result": value}) + "\n\n"
        for index, value in enumerate(replies, 1)
    ]
    calls = []

    def stream(req):
        assert req.headers["authorization"] == "Bearer " + provider.access
        headers = {"Content-Type": "text/event-stream"}
        if req.method == "GET":
            assert transport == "sse"
            return httpx.Response(
                200,
                headers=headers,
                text=(
                    f"event: endpoint\ndata: /messages?sessionId={provider.session}\n\n"
                    + "".join(messages)
                ),
            )
        body = json.loads(req.content)
        calls.append(body)
        if transport == "sse":
            assert req.url.params["sessionId"] == provider.session
            return httpx.Response(202)
        if "id" not in body:
            return httpx.Response(202)
        headers["Mcp-Session-Id"] = provider.session
        return httpx.Response(200, headers=headers, text=messages[body["id"] - 1])

    manager = ECOAuthManager(tmp_path, transport=httpx.MockTransport(stream))
    result = await ECMCPClient(policy, ECSecrets(), manager).prefetch(QUERY)
    assert "检索示例" in result.block and provider.session not in result.block
    assert calls[-2]["params"] == {"cursor": cursor}
    assert calls[-1]["id"] == 4
    assert calls[-1]["params"] == {"name": "search_docs", "arguments": {"question": QUERY}}


async def test_retry_does_not_reset_tool_call_limit(tmp_path, provider):
    manager = ECOAuthManager(tmp_path)
    policy = POLICY.model_copy(update={"max_calls_per_reply": 1})
    await login(manager, provider, policy)
    provider.reject = "tools/call"
    provider.reject_count = 1
    result = await ECMCPClient(policy, ECSecrets(), manager).prefetch(QUERY)
    assert not result.block and sum(name == "tools/call" for name, _, _ in provider.rpc) == 1


async def test_rejected_refresh_on_one_session_cannot_revoke_replacement(tmp_path, provider):
    manager = ECOAuthManager(tmp_path)
    await login(manager, provider)
    fresh = secrets.token_urlsafe()
    provider.token_body = {"access_token": fresh, "expires_in": 3600}
    assert await manager.get_valid_access_token(POLICY, force_refresh=True) == fresh
    await manager.mark_auth_failed(POLICY, failed_token=provider.access)
    assert await manager.get_valid_access_token(POLICY) == fresh


def test_start_rejects_cross_origin_and_accepts_actual_host(client, provider):
    assert client.put(EC, json={"server_url": URL}).is_success
    for host in ("127.0.0.1:8788", "localhost:5173", "[::1]:8787"):
        response = client.post(START, headers={"host": host})
        assert response.status_code == 200
        args = parse_qs(urlsplit(response.json()["authorization_url"]).query)
        assert args["redirect_uri"] == ["http://" + host + CALLBACK]
    assert client.post(START, headers={"host": "localhost:5173", "origin": ORIGIN}).status_code == 403
