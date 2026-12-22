"""Bounded MCP discovery. No tools/call, ambient credentials, cookies or redirect handling."""

import asyncio
import ipaddress
import json
import re
import socket
import time
from contextlib import asynccontextmanager
from urllib.parse import urljoin, urlsplit

import httpx

from twinforge.config import EnterpriseContextConfig, validate_mcp_endpoint
from twinforge.privacy import redact_credentials
from twinforge.storage import now_ms

from .ec_secrets import ECSecrets
from .enterprise_context import classify_tool_policy

_BODY_LIMIT = 256 * 1024
_PROTOCOL = "2025-03-26"
_SESSION = re.compile(r"[!-~]{1,1024}")
_TOOL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,127}")
_OPAQUE = re.compile(
    r"(?i)https?://\S+|[a-f0-9]{24,}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}"
    r"|(?=[a-z0-9_-]{0,63}\d)[a-z0-9_-]{32,}"
)


class ProtocolError(ValueError):
    pass


class UnsafeEndpoint(Exception):
    pass


class AuthRequired(Exception):
    def __init__(self, challenge):
        self.challenge = challenge


async def _private_trace(event, info):
    # httpcore logs response headers (which can reflect secrets) and exception text at DEBUG.
    # Remove those trace fields on this request only, leaving the actual response untouched.
    if event.endswith((".complete", ".failed")):
        info.clear()


def _public(ip):
    address = ipaddress.ip_address(ip)
    if isinstance(address, ipaddress.IPv6Address) and (
        address.ipv4_mapped
        or address.sixtofour
        or address.teredo
        or address not in ipaddress.ip_network("2000::/3")
    ):
        return False
    return address.is_global and not (
        address.is_multicast or address.is_reserved or address.is_loopback or address.is_link_local
    )


async def _resolve(url: str):
    try:
        validate_mcp_endpoint(url)
        target = httpx.URL(url)
        host = target.raw_host.decode("ascii")
        if not host or host.lower() != urlsplit(url).hostname:
            raise UnsafeEndpoint
        if host in ("127.0.0.1", "localhost", "::1"):
            return "::1" if host == "::1" else "127.0.0.1"
        addresses = await asyncio.get_running_loop().getaddrinfo(
            host, target.port or 443, type=socket.SOCK_STREAM
        )
        if not addresses or not all(_public(row[4][0]) for row in addresses):
            raise UnsafeEndpoint
        return str(ipaddress.ip_address(addresses[0][4][0]))
    except (ValueError, httpx.InvalidURL, UnicodeError):
        raise UnsafeEndpoint from None


def _same_origin(base, value, *, session=False):
    if not value or len(value) > 2048 or re.search(r"[\s\\#\x00-\x1f]", value):
        raise UnsafeEndpoint
    try:
        dest = urljoin(base, value)
        path, sep, query = dest.partition("?")
        validate_mcp_endpoint(path)
        if sep and not (
            session and re.fullmatch(r"(?i)session(?:_?id)?=[A-Za-z0-9._~%+-]{1,512}", query)
        ):
            raise UnsafeEndpoint
        original = httpx.URL(base)
        url = httpx.URL(dest)
        if url.scheme != original.scheme or url.netloc != original.netloc:
            raise UnsafeEndpoint
        return dest
    except (ValueError, httpx.InvalidURL):
        raise UnsafeEndpoint from None


async def _chunks(response, limit):
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        raise ProtocolError
    async for chunk in response.aiter_raw():
        limit[0] -= len(chunk)
        if limit[0] < 0:
            raise ProtocolError
        yield chunk


async def _json(response, limit):
    data = bytearray()
    async for chunk in _chunks(response, limit):
        data.extend(chunk)
    result = json.loads(data)
    if not isinstance(result, dict):
        raise ProtocolError
    return result


async def _events(response, limit):
    pending = bytearray()
    event, data = "", []
    async for chunk in _chunks(response, limit):
        pending.extend(chunk)
        lines = pending.split(b"\n")
        pending = lines.pop()
        for raw in lines:
            line = raw.rstrip(b"\r").decode("utf8")
            if not line:
                if data:
                    yield event, "\n".join(data)
                event, data = "", []
            else:
                field, _, value = line.partition(":")
                if field == "event":
                    event = value.lstrip(" ")
                elif field == "data":
                    data.append(value.lstrip(" "))


async def _event_reply(events, request_id):
    async for event, data in events:
        if event not in ("message", ""):
            continue
        response = json.loads(data)
        if isinstance(response, dict) and response.get("id") == request_id:
            return response
    raise ProtocolError


class Discovery:
    def __init__(self, transport, policy, secrets):
        self.transport = transport
        self.policy = policy
        self.url = self.post_url = policy.server_url
        self.headers = secrets.outbound(policy)
        # Short header values such as version numbers occur inside ordinary tool names.
        self.hidden = {self.url}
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
        self.reachable = False

    def clean(self, text):
        text = redact_credentials(redact_credentials(text, sorted(self.hidden, key=len, reverse=True)))
        text = re.sub(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069\ud800-\udfff]", " ", text)
        return _OPAQUE.sub("[已脱敏]", " ".join(text.split()))[:240]

    @asynccontextmanager
    async def request(self, target, payload=None, *, public=False):
        # Pin the approved numeric peer while preserving the original TLS identity and Host.
        # The low-level transport also avoids httpx's request-URL logging (private paths/SSE ids).
        url = httpx.URL(target)
        headers = {} if public else self.headers.copy()
        headers.update(
            {
                "Host": url.netloc.decode("ascii"),
                "Accept": "application/json"
                if public
                else "application/json, text/event-stream"
                if payload
                else "text/event-stream",
                "Accept-Encoding": "identity",
            }
        )
        req = httpx.Request(
            "POST" if payload else "GET",
            url.copy_with(host=self.peer),
            headers=headers,
            json=payload,
            extensions={
                "sni_hostname": url.raw_host.decode("ascii"),
                "timeout": httpx.Timeout(8, connect=5).as_dict(),
                "trace": _private_trace,
            },
        )
        res = await self.transport.handle_async_request(req)
        self.reachable = True
        try:
            if res.status_code in (401, 403) and not public:
                raise AuthRequired(res.headers.get("www-authenticate", ""))
            if 300 <= res.status_code < 400:
                raise UnsafeEndpoint
            if not res.is_success:
                raise ProtocolError
            yield res
        finally:
            await res.aclose()

    async def metadata(self, challenge):
        info = {
            "www_authenticate_present": bool(challenge),
            "authorization_servers": [],
            "scopes_supported": [],
        }
        match = re.search(r'(?i)\bresource_metadata\s*=\s*"([^"]{1,2048})"', challenge)
        if not match:
            return info
        try:
            async with asyncio.timeout(5):
                address = _same_origin(self.url, match[1])
                async with self.request(address, public=True) as response:
                    meta = await _json(response, [65536])
                servers = meta.get("authorization_servers")
                if isinstance(servers, list):
                    for server in servers[:3]:
                        if (
                            isinstance(server, str)
                            and server.startswith("https://")
                            and len(server) <= 512
                        ):
                            host = urlsplit(server).hostname
                            if host and self.clean(host) == host:
                                await _resolve(server)
                                info["authorization_servers"].append(host)
                scopes = meta.get("scopes_supported")
                if isinstance(scopes, list):
                    info["scopes_supported"] = [
                        s
                        for s in scopes[:10]
                        if isinstance(s, str)
                        and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9._:-]{0,63}", s)
                        and self.clean(s) == s
                    ]
        except (UnsafeEndpoint, OSError, httpx.HTTPError, ValueError, RecursionError):
            pass  # Optional, unauthenticated metadata never changes the original OAuth challenge.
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

    async def discover(self):
        self.peer = await _resolve(self.url)
        if self.policy.transport == "sse":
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
                return await self.tools()
        return await self.tools()

    async def tools(self):
        init = await self.rpc(
            "initialize",
            {
                "protocolVersion": _PROTOCOL,
                "capabilities": {},
                "clientInfo": {"name": "TwinForge", "version": "1.6"},
            },
            1,
        )
        version = init.get("protocolVersion")
        if not isinstance(version, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", version):
            raise ProtocolError
        if self.events is None:
            self.headers["MCP-Protocol-Version"] = version
        await self.rpc("notifications/initialized", {})
        tools = {}
        params = {}
        for index in range(2, 10):
            page = await self.rpc("tools/list", params, index)
            if not isinstance(page.get("tools"), list):
                raise ProtocolError
            for item in page["tools"]:
                name = item.get("name") if isinstance(item, dict) else None
                if not isinstance(name, str) or not _TOOL.fullmatch(name) or name != self.clean(name):
                    continue
                desc = item.get("description")
                tools[name] = {
                    "name": name,
                    "description": self.clean(desc) if isinstance(desc, str) else "",
                    **classify_tool_policy(name, self.policy),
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


async def probe_connector(
    policy: EnterpriseContextConfig, secrets: ECSecrets, token_status: str, registered_in_agy=False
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
    probe = None
    try:
        if not policy.server_url and policy.auth_type == "oauth" and registered_in_agy:
            # A registration is authority to check metadata only, never to contact that endpoint.
            result.update(tools_source="unprobed_oauth_proxy", auth_required=token_status != "valid")
            if token_status == "valid":
                status = "oauth_managed_by_agy"
                message = "本机 agy 授权有效。未发起直连，查看工具目录需填写请求地址。"
            else:
                status = "needs_reauth"
                message = "请在本机 agy 中完成 OAuth 授权。未发起直连，查看工具目录需填写请求地址。"
        elif not policy.server_url:
            status, message = "config_incomplete", "直连检测需要填写请求地址。"
        elif policy.auth_type == "api_key" and not (secrets.api_key or secrets.headers):
            status, message = "config_incomplete", "请填写 API Key 或鉴权请求头"
        else:
            async with (
                asyncio.timeout(12),
                httpx.AsyncHTTPTransport(trust_env=False, verify=True) as transport,
            ):
                probe = Discovery(transport, policy, secrets)
                try:
                    items = await probe.discover()
                    result.update(ok=True, tools=items, tools_source="live_probe")
                    status, message = "connected", f"连接成功，发现 {len(items)} 个工具"
                except AuthRequired as auth:
                    result["auth_required"] = True
                    if policy.auth_type == "api_key":
                        status, message = "auth_failed", "服务拒绝了鉴权信息，请检查 API Key 与请求头"
                    else:
                        result["oauth_discovery"] = await probe.metadata(auth.challenge)
                        result["tools_source"] = "unprobed_oauth_proxy"
                        if token_status == "valid":
                            status, message = (
                                "oauth_managed_by_agy",
                                "服务可达。授权由 agy 托管，直连无权读取工具目录。",
                            )
                        else:
                            status, message = (
                                "needs_reauth",
                                "服务要求授权，请在本机 agy 中完成 OAuth 登录",
                            )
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
        reachable=bool(probe and probe.reachable),
        latency_ms=int((time.monotonic() - start) * 1000),
        checked_at_ms=now_ms(),
    )
    return result
