"""Workspace-owned OAuth for MCP. Only public projections may leave this module."""

import asyncio
import base64
import hashlib
import hmac
import os
import re
import secrets
import stat
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal
from urllib.parse import parse_qsl, quote, urlencode, urlsplit
from zoneinfo import ZoneInfo

import httpx
from pydantic import Field

from twinforge.config import Config, digest, validate_mcp_endpoint
from twinforge.privacy import credential_field, redact_credentials
from twinforge.storage import HostingError, now_ms

from . import ec_http
from .ec_http import INITIALIZE, LOOPBACK, ProtocolError, UnsafeEndpoint
from .ec_secrets import MAX_PRIVATE_BYTES

CALLBACK = "/api/context/ec/oauth/callback"
REFRESH_LEEWAY_MS = 60_000
PENDING_MS = 600_000
EXPIRED = "OAuth 授权已失效，请点击「重新授权」完成登录"
DENIED = "您已取消 OAuth 授权"
FAILED = "OAuth 授权未完成，请重新发起授权"
INVALID_FILE = "本机 OAuth 状态文件损坏或权限异常，请检查权限后重新授权"
NETWORK_ERRORS = (
    OSError,
    httpx.HTTPError,
    httpx.InvalidURL,
    UnsafeEndpoint,
    ValueError,
    RecursionError,
    OverflowError,
)


class ECOAuthClientRecord(Config):
    issuer: str = Field("", repr=False)
    authorization_endpoint: str = Field("", repr=False)
    token_endpoint: str = Field("", repr=False)
    registration_endpoint: str = Field("", repr=False)
    resource: str = Field("", repr=False)
    redirect_uris: list[str] = Field(default_factory=list)
    client_id: str = Field("", repr=False)
    client_secret: str = Field("", repr=False)
    client_id_issued_at: int | None = None
    client_secret_expires_at: int | None = Field(None, ge=0)
    token_endpoint_auth_method: Literal["none", "client_secret_post", "client_secret_basic"] = "none"
    scopes_supported: list[str] = Field(default_factory=list, repr=False)


class ECOAuthTokenRecord(Config):
    access_token: str = Field("", repr=False, pattern=r"^[!-~]+$", max_length=16384)
    refresh_token: str = Field("", repr=False, pattern=r"^[!-~]*$", max_length=16384)
    token_type: str = "Bearer"
    scopes: list[str] = Field(default_factory=list, repr=False)
    obtained_at_ms: int = 0
    expires_at_ms: int | None = Field(None, ge=0, le=253402214399000)
    resource: str = Field("", repr=False)

    def valid(self, leeway=0):
        return bool(self.access_token) and (
            self.expires_at_ms is None or self.expires_at_ms > now_ms() + leeway
        )


class ECOAuthPendingRecord(Config):
    state: str = Field(min_length=16, max_length=256, repr=False)
    code_verifier: str = Field(min_length=43, max_length=128, repr=False)
    redirect_uri: str
    opener_origin: str
    server_url_hash: str
    resource: str = Field("", repr=False)
    issuer: str = Field("", repr=False)
    token_endpoint: str = Field("", repr=False)
    scopes: list[str] = Field(default_factory=list, repr=False)
    created_at_ms: int
    expires_at_ms: int = Field(ge=0, le=253402214399000)


class ECOAuthStoreData(Config):
    version: Literal[1] = 1
    server_url: str = Field("", repr=False)
    server_url_hash: str = ""
    client: ECOAuthClientRecord | None = None
    token: ECOAuthTokenRecord | None = None
    pending: list[ECOAuthPendingRecord] = Field(default_factory=list, max_length=5)
    last_error: str = Field("", repr=False)
    updated_at_ms: int = 0

    def hidden(self):
        values = {self.server_url}
        if self.client:
            values.add(self.client.client_secret)
        if self.token:
            values.update((self.token.access_token, self.token.refresh_token))
        for entry in self.pending:
            values.update((entry.state, entry.code_verifier))
        return values - {""}


def _iso(ms):
    return (
        datetime.fromtimestamp(ms / 1000, ZoneInfo("Asia/Shanghai")).isoformat()
        if ms is not None
        else None
    )


def redirect_origin(value: str):
    try:
        if not re.fullmatch(
            r"https?://(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?/?",
            value,
            re.IGNORECASE | re.ASCII,
        ):
            raise ValueError
        url = urlsplit(value)
        if url.port == 0:
            raise ValueError
        host = "[::1]" if url.hostname == "::1" else url.hostname
        if url.port and url.port != (443 if url.scheme == "https" else 80):
            host += f":{url.port}"
        return f"{url.scheme}://{host}"
    except (ValueError, TypeError):
        raise HostingError(422, "INVALID_REDIRECT_ORIGIN", "回调地址必须与本机控制台同源") from None


def clean_scopes(raw, hidden=()):
    if isinstance(raw, str):
        raw = raw.split()
    scopes = []
    for scope in raw if isinstance(raw, list) else ():
        if (
            isinstance(scope, str)
            and re.fullmatch(r"[a-zA-Z0-9._:/-]{1,64}", scope)
            and scope not in scopes
            and redact_credentials(scope, hidden) == scope
            and redact_credentials(scope) == scope
            and "://" not in scope
        ):
            scopes.append(scope)
            if len(scopes) == 20:
                break
    return scopes


def _challenge(header, key):
    match = re.search(rf'(?i)(?:^|[,\s]){key}\s*=\s*(?:"([^"]*)"|([^,\s]+))', header)
    return (match[1] or match[2] or "") if match else ""


async def _endpoint(value, base, *, authorize=False):
    if not isinstance(value, str) or not value or len(value) > 2048:
        raise ProtocolError
    path, sep, query = value.partition("?")
    if sep:
        if not authorize or re.search(r"[\s\\#\x00-\x1f\x7f]", query):
            raise ProtocolError
        reserved = {
            "client_id",
            "response_type",
            "redirect_uri",
            "state",
            "scope",
            "resource",
            "code_challenge",
            "code_challenge_method",
            "client_secret",
            "access_token",
            "code_verifier",
            "code",
        }
        if any(
            key.lower() in reserved
            or credential_field(key)
            or re.search(r"[\x00-\x1f\x7f\\]", key + value)
            for key, value in parse_qsl(query, keep_blank_values=True)
        ):
            raise ProtocolError
    validate_mcp_endpoint(path)
    if urlsplit(path).hostname in LOOPBACK and urlsplit(base).hostname not in LOOPBACK:
        raise UnsafeEndpoint
    await ec_http._resolve(path)
    return value


async def _metadata(transport, urls, *, skip_invalid=False):
    for url in dict.fromkeys(urls):
        async with ec_http.pinned_request(transport, url) as response:
            if response.status_code == 200:
                try:
                    return await ec_http._json(response, [MAX_PRIVATE_BYTES])
                except (ValueError, RecursionError):
                    if not skip_invalid:
                        raise
    raise ProtocolError


async def protected_resource(transport, url, challenge):
    target = urlsplit(url)
    root = f"{target.scheme}://{target.netloc}/.well-known/oauth-protected-resource"
    address = _challenge(challenge, "resource_metadata")
    candidates = [ec_http._same_origin(url, address)] if address else []
    meta = await _metadata(transport, [*candidates, root + target.path.rstrip("/"), root])
    resource = meta.get("resource", url)
    if not isinstance(resource, str) or not resource:
        raise ProtocolError
    resource = validate_mcp_endpoint(resource)
    if resource != url and not url.startswith(resource + "/"):
        raise ProtocolError
    methods = meta.get("bearer_methods_supported", ["header"])
    if not isinstance(methods, list) or "header" not in methods:
        raise ProtocolError
    scopes = clean_scopes(_challenge(challenge, "scope")) or clean_scopes(meta.get("scopes_supported"))
    servers = meta.get("authorization_servers")
    issuers = []
    if isinstance(servers, list):
        for server in servers[:10]:
            try:
                issuer = await _endpoint(server, url)
            except NETWORK_ERRORS:
                continue
            issuers.append(issuer.rstrip("/"))
            if len(issuers) == 3:
                break
    return resource, issuers, scopes


async def _discover(transport, url):
    request = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": INITIALIZE}
    async with ec_http.pinned_request(
        transport, url, payload=request, headers={"Accept": "application/json, text/event-stream"}
    ) as response:
        challenge = response.headers.get("www-authenticate", "") if response.status_code == 401 else ""
    resource, issuers, scopes = await protected_resource(transport, url, challenge)
    if not issuers:
        raise ProtocolError
    return resource, issuers[0], scopes


async def _server_metadata(transport, issuer, resource, scopes):
    target = urlsplit(issuer)
    root = f"{target.scheme}://{target.netloc}/.well-known/"
    meta = await _metadata(
        transport,
        [
            root + "oauth-authorization-server" + target.path,
            root + "openid-configuration" + target.path,
            issuer + "/.well-known/openid-configuration",
        ],
        skip_invalid=True,
    )
    declared = meta.get("issuer", issuer)
    if not isinstance(declared, str) or declared.rstrip("/") != issuer:
        raise ProtocolError
    pkce = meta.get("code_challenge_methods_supported", ["S256"])
    if not isinstance(pkce, list) or "S256" not in pkce:
        raise HostingError(422, "OAUTH_PKCE_UNSUPPORTED", "授权服务不支持 PKCE S256")
    methods = meta.get("token_endpoint_auth_methods_supported", [])
    if not isinstance(methods, list):
        raise ProtocolError
    registration = meta.get("registration_endpoint")
    return ECOAuthClientRecord(
        issuer=issuer,
        resource=resource,
        authorization_endpoint=await _endpoint(
            meta.get("authorization_endpoint"), issuer, authorize=True
        ),
        token_endpoint=await _endpoint(meta.get("token_endpoint"), issuer),
        registration_endpoint=await _endpoint(registration, issuer) if registration is not None else "",
        scopes_supported=scopes or clean_scopes(meta.get("scopes_supported")),
    ), methods


async def _register(transport, client, methods, uri):
    if not client.registration_endpoint:
        raise HostingError(422, "OAUTH_DCR_UNSUPPORTED", "授权服务未提供动态客户端注册接口")
    body = {
        "client_name": "TwinForge",
        "redirect_uris": [uri],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    }
    if client.scopes_supported:
        body["scope"] = " ".join(client.scopes_supported)
    fallback = next(
        (m for m in ("client_secret_post", "client_secret_basic") if m in methods),
        "client_secret_post" if not methods else None,
    )
    for attempt in range(2):
        async with ec_http.pinned_request(transport, client.registration_endpoint, payload=body) as res:
            if not attempt and res.status_code == 400 and "none" not in methods and fallback:
                body["token_endpoint_auth_method"] = fallback
                continue
            if res.status_code not in (200, 201):
                raise ProtocolError
            info = await ec_http._json(res, [MAX_PRIVATE_BYTES])
            break
    cid = info.get("client_id")
    secret = info.get("client_secret", "")
    if (
        not isinstance(cid, str)
        or not re.fullmatch(r"[!-~]{1,2048}", cid)
        or not isinstance(secret, str)
        or (secret and secret in cid)
    ):
        raise ProtocolError
    method = info.get("token_endpoint_auth_method", "client_secret_post" if secret else "none")
    if method != "none" and not secret:
        raise ProtocolError
    return ECOAuthClientRecord.model_validate(
        {
            **client.model_dump(),
            "redirect_uris": [uri],
            "client_id": cid,
            "client_secret": secret,
            "client_id_issued_at": info.get("client_id_issued_at"),
            "client_secret_expires_at": info.get("client_secret_expires_at"),
            "token_endpoint_auth_method": method,
            "scopes_supported": client.scopes_supported
            or clean_scopes(info.get("scope"), [secret] if secret else []),
        }
    )


class _Rejected(Exception):
    def __init__(self, invalid_client):
        self.invalid_client = invalid_client


async def _token_request(transport, client, form, resource, scopes, previous=None):
    headers = {}
    form["client_id"] = client.client_id
    if resource:
        form["resource"] = resource
    if client.token_endpoint_auth_method == "client_secret_basic":
        pair = quote(client.client_id, safe="") + ":" + quote(client.client_secret, safe="")
        headers["Authorization"] = "Basic " + base64.b64encode(pair.encode("ascii")).decode("ascii")
    elif client.token_endpoint_auth_method == "client_secret_post":
        form["client_secret"] = client.client_secret
    async with ec_http.pinned_request(
        transport, client.token_endpoint, headers=headers, form=form
    ) as res:
        try:
            info = await ec_http._json(res, [MAX_PRIVATE_BYTES])
        except (ValueError, RecursionError):
            if res.status_code == 401:
                raise _Rejected(False) from None
            raise
        error = info.get("error")
        if res.status_code == 401 or (
            res.status_code == 400
            and error in ("invalid_client", "invalid_grant", "unauthorized_client")
        ):
            raise _Rejected(error == "invalid_client")
        kind = info.get("token_type", "Bearer")
        if res.status_code != 200 or error or not isinstance(kind, str) or kind.lower() != "bearer":
            raise ProtocolError
    now = now_ms()
    duration = info.get("expires_in")
    if duration is not None and (
        type(duration) not in (str, int) or not re.fullmatch(r"\d{1,12}", str(duration))
    ):
        raise ProtocolError
    token = ECOAuthTokenRecord(
        access_token=info.get("access_token"),
        refresh_token=info.get("refresh_token") or (previous.refresh_token if previous else ""),
        resource=resource,
        obtained_at_ms=now,
        expires_at_ms=now + int(duration) * 1000 if duration is not None else None,
    )
    hidden = {token.access_token, token.refresh_token, client.client_secret, *form.values()} - {""}
    token.scopes = clean_scopes(info.get("scope"), hidden) or scopes
    return token


def _status(policy, data):
    token, client = data.token, data.client
    pending = data.pending[-1] if data.pending else None
    if not policy.server_url:
        state = "not_configured"
    elif pending:
        state = "authorizing"
    elif token and (token.valid() or token.refresh_token):
        state = "authorized"
    elif token or data.last_error == EXPIRED:
        state = "expired"
    else:
        state = "unauthorized"
    expires = token.expires_at_ms if token else None
    pending_expires = pending.expires_at_ms if pending else None
    scopes = (
        pending.scopes
        if pending
        else token.scopes
        if token
        else client.scopes_supported
        if client
        else []
    )
    host = urlsplit(client.issuer).hostname if client else ""
    hidden = data.hidden()
    return {
        "managed_by": "twinforge",
        "state": state,
        "has_token": bool(token and token.access_token),
        "has_refresh_token": bool(token and token.refresh_token),
        "needs_refresh": bool(token and token.refresh_token and not token.valid(REFRESH_LEEWAY_MS)),
        "expires_at": _iso(expires),
        "expires_at_ms": expires,
        "authorization_server_host": host if host and redact_credentials(host, hidden) == host else "",
        "scopes": clean_scopes(scopes, hidden),
        "client_registered": bool(client and client.client_id),
        "pending_expires_at": _iso(pending_expires),
        "pending_expires_at_ms": pending_expires,
        "last_error": data.last_error
        if data.last_error in (DENIED, FAILED, EXPIRED, INVALID_FILE)
        else "",
    }


def empty_status(policy):
    return _status(policy, ECOAuthStoreData())


class ECOAuthManager:
    callback = CALLBACK

    def __init__(self, folder: Path, *, on_update=None, transport=None, current_policy=None):
        self.folder = folder
        self.path = folder / "ec_oauth.json"
        self._refresh_lock = asyncio.Lock()
        self._on_update = on_update
        self._transport = transport
        self._current_policy = current_policy
        self.generation = 0
        self._exchanging: ECOAuthPendingRecord | None = None

    def transport(self):
        return self._transport or ec_http.safe_transport()

    def _check(self):
        if any(p.is_symlink() for p in (self.path, *self.path.parents)):
            raise HostingError(422, "EC_OAUTH_STORAGE_ERROR", INVALID_FILE)

    def _read(self):
        self._check()
        try:
            with os.fdopen(os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
                meta = os.fstat(f.fileno())
                if (
                    not stat.S_ISREG(meta.st_mode)
                    or meta.st_nlink != 1
                    or meta.st_mode & 0o077
                    or meta.st_size > MAX_PRIVATE_BYTES
                ):
                    raise ValueError
                raw = f.read(MAX_PRIVATE_BYTES + 1)
                if len(raw) > MAX_PRIVATE_BYTES:
                    raise ValueError
                return ECOAuthStoreData.model_validate_json(raw)
        except FileNotFoundError:
            return ECOAuthStoreData()
        except (OSError, ValueError):
            raise HostingError(422, "EC_OAUTH_STORAGE_ERROR", INVALID_FILE) from None

    def _write(self, data):
        self._check()
        try:
            data.pending = [entry for entry in data.pending if entry.expires_at_ms > now_ms()]
            if not (data.client or data.token or data.pending or data.last_error):
                self.path.unlink(missing_ok=True)
                return
            data.updated_at_ms = now_ms()
            raw = data.model_dump_json().encode()
            if len(raw) > MAX_PRIVATE_BYTES:
                raise ValueError
            self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.folder.chmod(0o700)
            with NamedTemporaryFile(dir=self.folder, delete=False) as tmp:
                try:
                    os.fchmod(tmp.fileno(), 0o600)
                    tmp.write(raw)
                    tmp.flush()
                    os.fsync(tmp.fileno())
                    Path(tmp.name).replace(self.path)
                finally:
                    Path(tmp.name).unlink(missing_ok=True)
        except (OSError, ValueError):
            raise HostingError(500, "EC_OAUTH_STORAGE_ERROR", "本机 OAuth 状态无法保存") from None

    def _current(self, policy):
        if not self._current_policy:
            return True
        current = self._current_policy()
        return current.server_url == policy.server_url and current.auth_type == policy.auth_type

    def _load(self, policy):
        # A stale in-flight probe must never evict a newer workspace binding.
        if not self._current(policy):
            return ECOAuthStoreData()
        data = self._read()
        if (
            not policy.server_url
            or policy.auth_type != "oauth"
            or data.server_url != policy.server_url
            or data.server_url_hash != digest(policy.server_url)
        ):
            if data != ECOAuthStoreData():
                self._write(ECOAuthStoreData())
                self.generation += 1
            return ECOAuthStoreData(
                server_url=policy.server_url, server_url_hash=digest(policy.server_url)
            )
        pending = [entry for entry in data.pending if entry.expires_at_ms > now_ms()]
        if len(pending) != len(data.pending):
            data.pending = pending
            self._write(data)
        return data

    def _notify(self, policy, data):
        if self._on_update:
            self._on_update(_status(policy, data)["state"])

    def public_status(self, policy):
        try:
            data = self._load(policy)
            # A polling browser can observe the gap after single-use consumption but before exchange.
            if self._exchanging and self._exchanging.server_url_hash == data.server_url_hash:
                data.pending.append(self._exchanging)
            return _status(policy, data)
        except (HostingError, ValueError, OSError, OverflowError):
            return _status(policy, ECOAuthStoreData(last_error=INVALID_FILE))

    def private_values(self):
        return self._read().hidden()

    def has_refresh_token(self, policy):
        token = self._load(policy).token
        return bool(token and token.refresh_token)

    async def clear(self):
        async with self._refresh_lock:
            self._write(ECOAuthStoreData())
            self.generation += 1

    async def start_auth(self, policy, origin):
        if policy.auth_type != "oauth":
            raise HostingError(409, "EC_AUTH_TYPE_NOT_OAUTH", "当前连接器认证方式不是 OAuth 2.0")
        if not policy.server_url:
            raise HostingError(422, "EC_SERVER_URL_REQUIRED", "请先配置并保存 EC MCP 请求地址")
        origin = redirect_origin(origin)
        uri = origin + self.callback
        async with self._refresh_lock:
            data = self._load(policy)
            cached = data.client
            registering = False
            try:
                async with asyncio.timeout(20):
                    async with self.transport() as transport:
                        resource, issuer, scopes = await _discover(transport, policy.server_url)
                    async with self.transport() as transport:
                        meta, methods = await _server_metadata(transport, issuer, resource, scopes)
                    if (
                        cached
                        and cached.client_id
                        and cached.issuer == issuer
                        and cached.token_endpoint == meta.token_endpoint
                        and cached.resource == resource
                        and uri in cached.redirect_uris
                        and (
                            not cached.client_secret_expires_at
                            or cached.client_secret_expires_at > now_ms() // 1000 + 60
                        )
                    ):
                        cached.authorization_endpoint = meta.authorization_endpoint
                        cached.scopes_supported = meta.scopes_supported or cached.scopes_supported
                        client = cached
                    else:
                        registering = True
                        async with self.transport() as transport:
                            client = await _register(transport, meta, methods, uri)
                        data.pending.clear()
                        data.token = None
            except NETWORK_ERRORS:
                if registering:
                    raise HostingError(502, "OAUTH_DCR_FAILED", "OAuth 客户端注册失败") from None
                raise HostingError(
                    502, "OAUTH_DISCOVERY_FAILED", "无法发现安全可用的 OAuth 授权服务"
                ) from None
            data.client = client
            now = now_ms()
            entry = ECOAuthPendingRecord(
                state=secrets.token_urlsafe(32),
                code_verifier=secrets.token_urlsafe(48),
                redirect_uri=uri,
                opener_origin=origin,
                server_url_hash=data.server_url_hash,
                issuer=issuer,
                resource=resource,
                token_endpoint=client.token_endpoint,
                scopes=clean_scopes(client.scopes_supported, data.hidden()),
                created_at_ms=now,
                expires_at_ms=now + PENDING_MS,
            )
            data.pending = [p for p in data.pending if p.expires_at_ms > now][-4:] + [entry]
            data.last_error = ""
            challenge = hashlib.sha256(entry.code_verifier.encode("ascii")).digest()
            params = {
                "response_type": "code",
                "client_id": client.client_id,
                "redirect_uri": uri,
                "state": entry.state,
                "code_challenge": base64.urlsafe_b64encode(challenge).rstrip(b"=").decode("ascii"),
                "code_challenge_method": "S256",
                "resource": resource,
            }
            if entry.scopes:
                params["scope"] = " ".join(entry.scopes)
            endpoint = client.authorization_endpoint
            self._write(data)
            self._notify(policy, data)
            return {
                "authorization_url": endpoint + ("&" if "?" in endpoint else "?") + urlencode(params),
                "state": entry.state,
                "expires_at": _iso(entry.expires_at_ms),
                "expires_at_ms": entry.expires_at_ms,
                "authorization_server": issuer,
                "scopes": entry.scopes,
            }

    def find_pending(self, policy, state):
        if not state or not state.isascii() or len(state) > 256:
            return None
        try:
            data = self._load(policy)
        except HostingError:
            return None
        match = None
        for entry in data.pending:
            if hmac.compare_digest(entry.state.encode(), state.encode()) and (
                entry.server_url_hash == data.server_url_hash and entry.expires_at_ms > now_ms()
            ):
                match = entry
        return match

    async def complete_callback(self, policy, state, code=None, error=None):
        async with self._refresh_lock:
            entry = self.find_pending(policy, state)
            if not entry:
                return False, "授权链接无效或已过期，请重新发起授权"
            data = self._load(policy)
            if entry not in data.pending:
                return False, "授权链接已过期，请重新发起授权"
            data.pending.remove(entry)
            self._write(data)  # Consume before the first await, including on denial or cancellation.
            client = data.client
            message = DENIED if error == "access_denied" else FAILED
            if (
                not error
                and code
                and len(code) <= 8192
                and client
                and entry.issuer == client.issuer
                and entry.token_endpoint == client.token_endpoint
                and entry.resource == client.resource
                and entry.redirect_uri in client.redirect_uris
            ):
                self._exchanging = entry
                try:
                    async with asyncio.timeout(12), self.transport() as transport:
                        data.token = await _token_request(
                            transport,
                            client,
                            {
                                "grant_type": "authorization_code",
                                "code": code,
                                "redirect_uri": entry.redirect_uri,
                                "code_verifier": entry.code_verifier,
                            },
                            entry.resource,
                            entry.scopes,
                        )
                except _Rejected as exc:
                    if exc.invalid_client:
                        data.client = data.token = None
                        data.pending.clear()
                except NETWORK_ERRORS:
                    pass
                else:
                    data.pending.clear()
                    data.last_error = ""
                    self._write(data)
                    self.generation += 1
                    self._notify(policy, data)
                    return True, "OAuth 授权已完成"
                finally:
                    self._exchanging = None
            data.last_error = message
            self._write(data)
            self._notify(policy, data)
            return False, message

    def _expire(self, policy, data, invalid_client=False):
        data.token = None
        if invalid_client:
            data.client = None
            data.pending.clear()
        data.last_error = EXPIRED
        self._write(data)
        self.generation += 1
        self._notify(policy, data)

    async def mark_auth_failed(self, policy, *, failed_token=None):
        async with self._refresh_lock:
            data = self._load(policy)
            if data.token and (not failed_token or data.token.access_token == failed_token):
                self._expire(policy, data)

    async def get_valid_access_token(self, policy, *, force_refresh=False, failed_token=None):
        initial = self._load(policy).token
        if not initial:
            return None
        if not force_refresh and initial.valid(REFRESH_LEEWAY_MS):
            return initial.access_token
        async with self._refresh_lock:
            data = self._load(policy)
            token = data.token
            if not token:
                return None
            if not force_refresh and (
                token.valid(REFRESH_LEEWAY_MS) or (token != initial and token.valid())
            ):
                return token.access_token
            if force_refresh and failed_token and token.access_token != failed_token and token.valid():
                return token.access_token
            if not token.refresh_token or not data.client:
                return token.access_token if not force_refresh and token.valid() else None
            try:
                async with asyncio.timeout(8), self.transport() as transport:
                    refreshed = await _token_request(
                        transport,
                        data.client,
                        {
                            "grant_type": "refresh_token",
                            "refresh_token": token.refresh_token,
                        },
                        token.resource or data.client.resource,
                        token.scopes,
                        token,
                    )
            except _Rejected as exc:
                self._expire(policy, data, exc.invalid_client)
                return None
            except NETWORK_ERRORS:
                if not force_refresh and token.valid():
                    return token.access_token
                raise HostingError(
                    502, "OAUTH_REFRESH_FAILED", "授权服务暂时不可用，请稍后重试"
                ) from None
            if not self._current(policy):
                return None
            data.token = refreshed
            data.last_error = ""
            self._write(data)
            self._notify(policy, data)
            return refreshed.access_token if refreshed.valid() else None
