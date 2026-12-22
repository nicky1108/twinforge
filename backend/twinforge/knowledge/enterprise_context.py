"""Enterprise Context policy at the two transport boundaries and local status probe."""

import json
import re
from datetime import UTC, datetime
from mmap import ACCESS_READ, mmap
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from twinforge.config import (
    EnterpriseContextConfig,
    Workspace,
    atomic_write,
    digest,
    validate_mcp_endpoint,
)
from twinforge.storage import now_ms

_WRITE_KINDS = {"execute", "edit", "write", "delete", "move", "terminal", "shell", "bash"}
_MUTATION = re.compile(
    r"(?:^|[._/-])(?:create|update|delete|remove|write|set|put|post|drop|run|send|grant|revoke|"
    r"edit|move|terminal|shell|bash|modify|insert|upload|append|patch|save)(?:[._/-]|$)|exec",
    re.IGNORECASE,
)
_READ_PREFIXES = (
    "get_",
    "list_",
    "search",
    "query",
    "ask",
    "read_",
    "fetch_",
    "lookup_",
    "describe_",
    "context_graph_",
)
_LEAF = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}")


def supports_ec(agent_id, protocol):
    return protocol == "acp" or (agent_id == "agy" and protocol == "cli")


def build_acp_mcp_servers(policy: EnterpriseContextConfig | None):
    if (
        policy
        and policy.enabled
        and policy.pass_server_in_acp_session
        and policy.server_url
        and policy.server_name in policy.allowed_mcp_servers
        and policy.server_name not in policy.denied_mcp_servers
    ):
        return [{"type": "http", "name": policy.server_name, "url": policy.server_url, "headers": []}]
    return []


def _tool_identity(call, policy):
    meta = call.get("_meta", {})
    if not isinstance(meta, dict):
        return None
    server = meta.get("mcpServer", call.get("serverName"))
    if ("mcpServer" in meta or "serverName" in call) and (
        not isinstance(server, str) or not server or call.get("serverName", server) != server
    ):
        return None
    # Prefer structured fields. Never search free-form titles for an allowed substring.
    name = call.get("toolName", call.get("name", call.get("title")))
    if not isinstance(name, str) or len(name) > 202:
        return None
    original = name
    candidates = set(policy.allowed_mcp_servers + policy.denied_mcp_servers)
    for candidate in sorted(candidates, key=len, reverse=True):
        prefixes = (
            f"mcp__{candidate}__",
            f"mcp_{candidate}_",
            f"{candidate}:",
            f"{candidate}/",
            f"{candidate}.",
        )
        prefix = next((p for p in prefixes if name.startswith(p)), None)
        if prefix:
            if server is not None and server != candidate:
                return None
            server, name = candidate, name[len(prefix) :]
            break
    if not server or not _LEAF.fullmatch(name) or call.get("name", name) not in (original, name):
        return None
    return server, name


def _readable_server(call, policy):
    if not isinstance(call, dict):
        return None
    kind = call.get("kind", "")
    if not isinstance(kind, str) or kind.strip().lower() in _WRITE_KINDS:
        return None
    identity = _tool_identity(call, policy)
    if not identity:
        return None
    server, tool = identity
    if server in policy.denied_mcp_servers or server not in policy.allowed_mcp_servers:
        return None
    if tool == "list_context_set_ids":
        return server
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", tool)
    if _MUTATION.search(words) or words.lower() == "personal_context_search":
        return None
    if tool == policy.preferred_tool or tool.startswith(_READ_PREFIXES):
        return server
    return None


def evaluate_acp_permission(params, policy: EnterpriseContextConfig | None, calls_used: int):
    """Return the wire result and the server actually granted a single invocation."""
    cancelled = {"outcome": {"outcome": "cancelled"}}
    if not isinstance(params, dict) or not isinstance(params.get("options"), list):
        return cancelled, None
    server = None
    if policy and policy.enabled and calls_used < policy.max_calls_per_reply:
        server = _readable_server(params.get("toolCall"), policy)
    kind = "allow_once" if server else "reject_once"
    options = [opt for opt in params["options"] if isinstance(opt, dict)]
    for opt in options:
        oid = opt.get("optionId")
        if (
            opt.get("kind") == kind
            and isinstance(oid, str)
            and oid.strip()
            and sum(o.get("optionId") == oid for o in options) == 1
        ):
            return {"outcome": {"outcome": "selected", "optionId": oid}}, server
    return cancelled, None


def _mcp_rules(servers):
    return [
        rule
        for s in servers
        for rule in (f"mcp({s}:*)", f"mcp({s}/*)", f"mcp(mcp_{s}_*)", f"mcp(*{s}*)")
    ]


def build_agy_mcp_settings(policy: EnterpriseContextConfig | None, allow_tools: bool):
    policy = policy or EnterpriseContextConfig()
    allow = _mcp_rules(policy.allowed_mcp_servers) if allow_tools and policy.enabled else []
    deny = ["Bash", "Edit", "Write"]
    if not allow:
        deny.append("mcp(*)")
    return {"permissions": {"allow": allow, "deny": deny + _mcp_rules(policy.denied_mcp_servers)}}


def write_agy_mcp_settings(directory: Path, settings: dict) -> Path:
    data = json.dumps(settings, sort_keys=True, separators=(",", ":"))
    path = directory / f"settings-{digest(data)[:12]}.json"
    # atomic_write uses a private 0600 temporary file, also when replacing an old file.
    atomic_write(path, data)
    return path


# Project only selected JSON paths. Skip unknown subtrees and string values by
# offsets so credentials never become Python strings, even inside headers/env.
_JSON_TOKEN = re.compile(
    rb'\s*(?P<token>"[^"\\\x00-\x1f]*+(?:\\(?:["\\/bfnrt]|u[\da-fA-F]{4})[^"\\\x00-\x1f]*+)*+"'
    rb"|[{}\[\],:]|true|false|null|-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?)"
)
_MAX_FILE = 2 * 1024 * 1024


def _project(source, fields):
    pos = 0

    def token():
        nonlocal pos
        match = _JSON_TOKEN.match(source, pos)
        if not match:
            raise ValueError
        pos = match.end()
        return match.start("token")

    def value(start, select, depth):
        if depth > 48:
            raise ValueError
        kind = source[start]
        if kind not in b"{[":
            if kind in b"}],:":
                raise ValueError
            if select is bool:
                return kind == ord('"') and pos - start > 2
            if select is str and pos - start <= 4096:
                return json.loads(source[start:pos])
            return None
        closing = ord("}") if kind == ord("{") else ord("]")
        keep = isinstance(select, dict)
        result = {}
        i = token()
        if source[i] != closing:
            while True:
                key = None
                if kind == ord("{"):
                    if source[i] != ord('"'):
                        raise ValueError
                    if keep and pos - i <= 4096:
                        key = json.loads(source[i:pos])
                    if source[token()] != ord(":"):
                        raise ValueError
                    i = token()
                child = select.get(key) if keep else None
                item = value(i, child, depth + 1)
                if child is not None:
                    result[key] = item
                sep = source[token()]
                if sep == closing:
                    break
                if sep != ord(","):
                    raise ValueError
                i = token()
        return result if keep else None

    result = value(token(), fields, 0)
    if not re.compile(rb"\s*").fullmatch(source, pos) or not isinstance(result, dict):
        raise ValueError
    return result


def _metadata(path, fields):
    try:
        if not path.is_file() or path.is_symlink() or not 0 < path.stat().st_size <= _MAX_FILE:
            return {}
        with path.open("rb") as file, mmap(file.fileno(), 0, access=ACCESS_READ) as source:
            if len(source) <= _MAX_FILE:
                return _project(source, fields)
    except (OSError, ValueError, OverflowError, RecursionError):
        pass
    return {}


def _server_url(server):
    if isinstance(server, dict):
        for key in ("url", "serverUrl"):
            raw = server.get(key)
            if not isinstance(raw, str):
                continue
            try:
                url = urlsplit(raw)
                host = url.netloc.rsplit("@", 1)[-1]
                clean = validate_mcp_endpoint(f"{url.scheme}://{host}{url.path}")
                if clean and len(clean) <= 512:
                    return clean
            except ValueError:
                continue
    return ""


def _expiry(value):
    try:
        if isinstance(value, str) and not value.isdecimal():
            dt = datetime.fromisoformat(value)
            return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
        if type(value) in (int, float, str):
            seconds = float(value)
            if seconds > 10**11:
                seconds /= 1000
            return datetime.fromtimestamp(seconds, UTC)
    except (ValueError, OverflowError, OSError):
        pass
    return None


def _store_status(root, store, server_name, url, now):
    path = root / store / "mcp_oauth_tokens.json"
    fields = {
        "expires_at": str,
        "expiresAt": str,
        "refresh_token": bool,
        "refreshToken": bool,
        "access_token": bool,
        "accessToken": bool,
    }
    targets = {name: fields for name in ([url, url + "/", server_name] if url else [server_name])}
    data = _metadata(path, {**targets, "tokens": targets, "servers": targets})
    entry = next(
        (
            mapping[target]
            for target in targets
            for mapping in (data, data.get("tokens"), data.get("servers"))
            if isinstance(mapping, dict) and isinstance(mapping.get(target), dict)
        ),
        None,
    )
    status = "missing"
    expires = None
    if entry is not None:
        expires = _expiry(entry.get("expires_at", entry.get("expiresAt")))
        status = ("expired" if expires <= now else "valid") if expires else "unknown"
    return {
        "store": store,
        "file_exists": path.is_file(),
        "has_entry": entry is not None,
        "has_refresh_token": bool(entry and (entry.get("refresh_token") or entry.get("refreshToken"))),
        "has_access_token": bool(entry and (entry.get("access_token") or entry.get("accessToken"))),
        "token_status": status,
        "expires_at": expires.astimezone(ZoneInfo("Asia/Shanghai")).isoformat() if expires else None,
    }


def probe_enterprise_context_status(ws: Workspace, active_agent, *, home=None):
    root = Path(home or Path.home()) / ".gemini"
    policy = ws.enterprise_context
    config = root / "config/mcp_config.json"
    names = {name: {} for name in policy.denied_mcp_servers}
    names[policy.server_name] = {"url": str, "serverUrl": str}
    servers = _metadata(config, {"mcpServers": names}).get("mcpServers") or {}
    registered = isinstance(servers.get(policy.server_name), dict)
    local_url = _server_url(servers.get(policy.server_name))
    url = policy.server_url or local_url
    aid = (active_agent or {}).get("id") or (active_agent or {}).get("agent_id")
    protocol = (active_agent or {}).get("protocol")
    supported = supports_ec(aid, protocol)
    now = datetime.now(UTC)
    stores = [
        _store_status(root, store, policy.server_name, url, now)
        for store in ("antigravity-cli", "antigravity-acp", "antigravity")
    ]
    order = ("valid", "expired", "unknown", "missing")
    best = min(stores, key=lambda s: order.index(s["token_status"]))
    warnings = []
    hint = ""
    injected = protocol == "acp" and bool(build_acp_mcp_servers(policy))
    if not policy.enabled:
        status = "disabled"
    else:
        if not supported:
            warnings.append("请启动支持 EC 的 ACP 或 agy CLI 底座")
        if not registered:
            warnings.append("本机 agy 尚未注册该 MCP 服务")
        if local_url and policy.server_url and local_url != policy.server_url:
            warnings.append("工作区地址与本机 MCP 配置不同，请核对所用服务")
        if not supported or not (injected or registered):
            status = "not_configured"
        elif best["token_status"] != "valid":
            status = "needs_reauth"
            if best["token_status"] == "expired":
                warnings.append(f"OAuth 令牌已于 {best['expires_at']} 过期")
            else:
                warnings.append("未检测到有效的 OAuth 授权元数据")
            hint = "请在本机终端重新完成 agy MCP OAuth 授权后点击刷新状态。未授权期间分身会自动降级且不编造内容。"
        else:
            status = "ready"
        if protocol == "acp" and not any(s["has_entry"] for s in stores[:2]):
            warnings.append("ACP 对应目录（antigravity-cli / antigravity-acp）未检测到该服务的授权记录")
    return {
        "twin_id": ws.workspace_id,
        "enabled": policy.enabled,
        "status": status,
        "server_name": policy.server_name,
        "configured_server_url": policy.server_url,
        "resolved_server_url": url,
        "mcp_config_found": config.is_file(),
        "server_registered_in_agy": registered,
        "denied_servers_present_locally": [s for s in policy.denied_mcp_servers if s in servers],
        "token_status": best["token_status"],
        "token_expires_at": best["expires_at"],
        "token_stores": stores,
        "active_agent_id": aid,
        "active_agent_protocol": protocol,
        "ec_supported_by_active_agent": supported,
        "warnings": warnings,
        "reauth_hint": hint,
        "checked_at_ms": now_ms(),
    }
