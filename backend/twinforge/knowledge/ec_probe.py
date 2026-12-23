"""Bounded MCP sessions shared by tool discovery and read-only retrieval."""

import asyncio
import re
import time
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

import httpx

from twinforge.config import EnterpriseContextConfig
from twinforge.privacy import redact_credentials
from twinforge.storage import HostingError, now_ms

from . import ec_http
from .ec_http import (
    INITIALIZE,
    ProtocolError,
    UnsafeEndpoint,
    _event_reply,
    _events,
    _json,
    _same_origin,
)
from .ec_oauth import EXPIRED, NETWORK_ERRORS, ECOAuthManager, protected_resource
from .ec_secrets import ECSecrets
from .enterprise_context import classify_tool_policy

_BODY_LIMIT = 256 * 1024
_SESSION = re.compile(r"[!-~]{1,1024}")
_TOOL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,127}")
_OPAQUE = re.compile(
    r"(?i)https?://\S+|[a-f0-9]{24,}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}"
    r"|(?=[a-z0-9_-]{0,63}\d)[a-z0-9_-]{32,}"
)


class AuthRequired(Exception):
    def __init__(self, challenge="", status=401):
        super().__init__()
        self.challenge = challenge
        self.status = status
        self.discovery = None
        self.had_token = False


class Discovery:
    discover_auth_on_rejection = False

    def __init__(self, transport, policy, secrets):
        self.transport = transport
        self.policy = policy
        self.url = self.post_url = policy.server_url
        self.headers = secrets.outbound(policy)
        # Short header values such as version numbers occur inside ordinary tool names.
        self.hidden = {self.url}
        if secrets.api_key:
            self.hidden.add(secrets.api_key)
        self.hidden.update(
            value for value in (*self.headers.values(), *secrets.private_values()) if len(value) >= 6
        )
        target = urlsplit(self.url)
        if target.path:
            self.hidden.add(target.path)
        if target.hostname:
            self.hidden.add(target.hostname)
        self.limit = [_BODY_LIMIT]
        self.events = None
        self.schemas = {}
        self.next_id = 3
        self.reachable = False

    def clean(self, text):
        text = redact_credentials(redact_credentials(text, sorted(self.hidden, key=len, reverse=True)))
        text = re.sub(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069\ud800-\udfff]", " ", text)
        return _OPAQUE.sub("[已脱敏]", " ".join(text.split()))[:240]

    @asynccontextmanager
    async def request(self, target, payload=None):
        accept = "application/json, text/event-stream" if payload else "text/event-stream"
        async with ec_http.pinned_request(
            self.transport,
            target,
            peer=self.peer,
            payload=payload,
            headers={**self.headers, "Accept": accept},
        ) as res:
            self.reachable = True
            if res.status_code in (401, 403):
                raise AuthRequired(res.headers.get("www-authenticate", ""), res.status_code)
            if not res.is_success:
                raise ProtocolError
            yield res

    async def metadata(self, challenge):
        info = {
            "www_authenticate_present": bool(challenge),
            "authorization_servers": [],
            "scopes_supported": [],
        }
        try:
            async with asyncio.timeout(5):
                _, servers, scopes = await protected_resource(self.transport, self.url, challenge)
                for server in servers:
                    host = urlsplit(server).hostname
                    if host and self.clean(host) == host:
                        info["authorization_servers"].append(host)
                info["scopes_supported"] = [s for s in scopes if self.clean(s) == s]
        except NETWORK_ERRORS:
            pass
        return info

    async def rpc(self, method, params, request_id=None):
        body = {"jsonrpc": "2.0", "method": method, "params": params}
        if request_id is not None:
            body["id"] = request_id
        async with self.request(self.post_url, body) as response:
            if request_id is None:
                return
            if self.events is None:
                if request_id == 1 and (session := response.headers.get("mcp-session-id")):
                    if not _SESSION.fullmatch(session):
                        raise ProtocolError
                    self.hidden.add(session)
                    self.headers["Mcp-Session-Id"] = session
                if response.headers.get("content-type", "").lower().startswith("text/event-stream"):
                    reply = await _event_reply(_events(response, self.limit), request_id)
                else:
                    reply = await _json(response, self.limit)
        if self.events is not None:
            reply = await _event_reply(self.events, request_id)
        if (
            reply.get("id") != request_id
            or "error" in reply
            or not isinstance(reply.get("result"), dict)
        ):
            raise ProtocolError
        return reply["result"]

    @asynccontextmanager
    async def session(self):
        self.peer = await ec_http._resolve(self.url)
        if self.policy.transport != "sse":
            yield
            return
        async with asyncio.timeout(5) as handshake, self.request(self.url) as response:
            limit = [32768]
            self.events = _events(response, limit)
            event, path = await anext(self.events, ("", ""))
            handshake.reschedule(None)
            if event != "endpoint":
                raise ProtocolError
            self.post_url = _same_origin(self.url, path, session=True)
            if "=" in self.post_url:
                self.hidden.add(self.post_url.split("=", 1)[1])
            limit[0] = _BODY_LIMIT
            yield

    def tool_policy(self, name):
        return classify_tool_policy(name, self.policy)

    async def tools(self):
        init = await self.rpc("initialize", INITIALIZE, 1)
        version = init.get("protocolVersion")
        if not isinstance(version, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", version):
            raise ProtocolError
        if self.events is None:
            self.headers["MCP-Protocol-Version"] = version
        await self.rpc("notifications/initialized", {})
        tools = {}
        params = {}
        for index in range(2, 10):
            self.next_id = index + 1
            page = await self.rpc("tools/list", params, index)
            if not isinstance(page.get("tools"), list):
                raise ProtocolError
            for item in page["tools"]:
                name = item.get("name") if isinstance(item, dict) else None
                if not isinstance(name, str) or not _TOOL.fullmatch(name) or name != self.clean(name):
                    continue
                schema = item.get("inputSchema", {})
                if isinstance(schema, dict):
                    self.schemas[name] = schema
                desc = item.get("description")
                tools[name] = {
                    "name": name,
                    "description": self.clean(desc) if isinstance(desc, str) else "",
                    **self.tool_policy(name),
                }
                if len(tools) > 512:
                    raise ProtocolError
            cursor = page.get("nextCursor")
            if not cursor:
                return list(tools.values())
            if not isinstance(cursor, str) or len(cursor) > 2048:
                raise ProtocolError
            self.hidden.add(cursor)
            params = {"cursor": cursor}
        raise ProtocolError


async def run_session(policy, secrets, oauth, *, retrieve=None, discovery=Discovery):
    """One bounded operation. Recreate the whole session once after a rejected bearer."""
    use_oauth = policy.auth_type == "oauth"
    hidden = oauth.private_values() if use_oauth and oauth else set()
    token = await oauth.get_valid_access_token(policy) if use_oauth and oauth else None
    if use_oauth and not token and retrieve:
        raise AuthRequired
    for attempt in range(2):
        async with oauth.transport() if oauth else ec_http.safe_transport() as transport:
            probe = discovery(transport, policy, secrets)
            if use_oauth:
                probe.headers = {}
                if token:
                    probe.headers = {
                        k: v for k, v in secrets.headers.items() if k.lower() != "authorization"
                    }
                    probe.headers["Authorization"] = "Bearer " + token
                    hidden.update(oauth.private_values())
                    hidden.add(token)
                probe.hidden.update(hidden)
            try:
                async with probe.session():
                    if use_oauth and not token:
                        await probe.rpc("initialize", INITIALIZE, 1)
                        raise AuthRequired
                    tools = await probe.tools()
                    return await retrieve(probe, tools) if retrieve else tools
            except AuthRequired as auth:
                if not use_oauth:
                    if probe.discover_auth_on_rejection and auth.status == 401:
                        auth.discovery = await probe.metadata(auth.challenge)
                    raise
                if token and auth.status == 401:
                    if not attempt and oauth.has_refresh_token(policy):
                        fresh = await oauth.get_valid_access_token(
                            policy, force_refresh=True, failed_token=token
                        )
                        if fresh:
                            token = fresh
                            continue
                    await oauth.mark_auth_failed(policy, failed_token=token)
                auth.had_token = bool(token)
                if not retrieve:
                    auth.discovery = await probe.metadata(auth.challenge)
                raise


async def probe_connector(
    policy: EnterpriseContextConfig,
    secrets: ECSecrets,
    oauth: ECOAuthManager | None = None,
    *,
    allow_oauth: bool = True,
):
    start = time.monotonic()
    result = {
        "ok": False,
        "reachable": False,
        "auth_required": False,
        "tools": [],
        "tools_source": "none",
        "auth_type": policy.auth_type,
        "transport": policy.transport,
        "server_name": policy.server_name,
    }
    try:
        if not policy.server_url:
            status, message = "config_incomplete", "直连检测需要填写请求地址。"
        elif policy.auth_type == "api_key" and not (secrets.api_key or secrets.headers):
            status, message = "config_incomplete", "请填写 API Key 或鉴权请求头"
        else:
            async with asyncio.timeout(12):
                items = await run_session(policy, secrets, oauth if allow_oauth else None)
            result.update(ok=True, reachable=True, tools=items, tools_source="live_probe")
            status, message = "connected", f"连接成功，发现 {len(items)} 个工具"
    except AuthRequired as auth:
        result.update(auth_required=True, reachable=True)
        if policy.auth_type == "api_key":
            status, message = "auth_failed", "服务拒绝了鉴权信息，请检查 API Key 与请求头"
        else:
            result["oauth_discovery"] = auth.discovery
            status = "needs_reauth"
            message = (
                EXPIRED if auth.had_token else "服务要求 OAuth 授权，请点击「发起 OAuth 授权」完成登录"
            )
    except HostingError:
        status, message = "unreachable", "无法获取 OAuth 授权，请检查本机授权状态或稍后重试"
    except UnsafeEndpoint:
        status, message = "unsafe_endpoint", "已拦截不安全的地址、域名解析或跳转"
    except (TimeoutError, httpx.TimeoutException):
        status, message = "unreachable", "检测超时，请检查网络和服务地址"
    except (OSError, httpx.HTTPError):
        status, message = "unreachable", "连接失败，请检查网络、地址和 TLS 证书"
    except (ValueError, RecursionError, httpx.InvalidURL):
        status, message = "protocol_error", "MCP 响应无效或超出限制，请核对传输方式与服务地址"
    result.update(
        probe_status=status,
        message=message,
        latency_ms=int((time.monotonic() - start) * 1000),
        checked_at_ms=now_ms(),
    )
    return result
