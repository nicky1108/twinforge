"""Enterprise Context policy at the two transport boundaries and local status probe."""

import json
import re
import shutil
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
    r"edit|move|terminal|shell|bash|modify|insert|upload|append|patch|save|upsert|publish|"
    r"share|invite|rename|replace|add|submit|approve|cancel|archive|restore)(?:[._/-]|$)|exec",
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
        return [
            {
                "type": "sse" if policy.transport == "sse" else "http",
                "name": policy.server_name,
                "url": policy.server_url,
                "headers": [],
            }
        ]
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
    result = classify_tool_policy(tool, policy, server=server)
    return server if result["policy_status"] == "allowed" else None


def classify_tool_policy(tool, policy, *, server=None):
    """Discovery and ACP permissions must apply the same restrictions, even to preferred tools."""
    server = server or policy.server_name
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", tool)
    readable = bool(_LEAF.fullmatch(tool)) and (
        tool == "list_context_set_ids"
        or (
            not _MUTATION.search(words)
            and words.lower().replace("-", "_") != "personal_context_search"
            and (tool == policy.preferred_tool or tool.startswith(_READ_PREFIXES))
        )
    )
    if server in policy.denied_mcp_servers or server not in policy.allowed_mcp_servers:
        status, reason = "server_blocked", "服务未放行"
    elif tool in policy.denied_tools:
        status, reason = "denied_by_tool_blacklist", "工具黑名单拦截"
    elif not readable:
        status, reason = "not_read_only", "写操作或未确认只读"
    elif policy.allowed_tools and tool not in policy.allowed_tools:
        status, reason = "not_allowlisted", "未在工具白名单"
    else:
        status, reason = "allowed", "允许只读"
    return {"read_only": readable, "policy_status": status, "policy_reason": reason}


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
    if allow and policy.allowed_tools:
        allow = [
            rule
            for server in policy.allowed_mcp_servers
            for tool in policy.allowed_tools
            if classify_tool_policy(tool, policy, server=server)["policy_status"] == "allowed"
            for rule in (
                f"mcp({server}:{tool})",
                f"mcp({server}/{tool})",
                f"mcp(mcp_{server}_{tool})",
                f"mcp(mcp__{server}__{tool})",
            )
        ]
    if allow and (policy.allowed_tools or policy.denied_tools != ["personal_context_search"]):
        deny.extend(
            f"mcp(*{name}*)"
            for name in dict.fromkeys(["personal_context_search", *policy.denied_tools])
        )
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
        keep = kind == ord("{") and isinstance(select, dict)
        result = {}
        i = token()
        if source[i] != closing:
            while True:
                key = None
                if kind == ord("{"):
                    if source[i] != ord('"'):
                        raise ValueError
                    if keep and select and pos - i <= 4096:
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
        if path.parent.parent.is_symlink() or path.parent.is_symlink() or path.is_symlink():
            return {}
        if not path.is_file() or not 0 < path.stat().st_size <= _MAX_FILE:
            return {}
        with path.open("rb") as file, mmap(file.fileno(), 0, access=ACCESS_READ) as source:
            if len(source) <= _MAX_FILE:
                return _project(source, fields)
    except (OSError, ValueError, OverflowError, RecursionError):
        pass
    return {}


def _server_url(server):
    """Return a lookup key only. Never use agy's registration to initiate a request."""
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


def _store_status(root, store, policy, local_url, now):
    path = root / store / "mcp_oauth_tokens.json"
    fields = {
        "expires_at": str,
        "expiresAt": str,
        "refresh_token": bool,
        "refreshToken": bool,
        "access_token": bool,
        "accessToken": bool,
    }
    targets = {}
    for url in (policy.server_url, local_url):
        if url:
            targets[url] = targets[url + "/"] = fields
    targets[policy.server_name] = fields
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


def probe_enterprise_context_status(ws: Workspace, active_agent, *, home=None, last_probe=None):
    """Internal registration and expiry projection. URLs must stay inside the backend."""
    policy = ws.enterprise_context
    aid = (active_agent or {}).get("id") or (active_agent or {}).get("agent_id")
    protocol = (active_agent or {}).get("protocol")
    supported = supports_ec(aid, protocol)
    now = datetime.now(UTC)
    oauth = policy.auth_type == "oauth"
    root = Path(home or Path.home()) / ".gemini"
    config = root / "config/mcp_config.json"
    # Empty projections record key presence without decoding anything inside those services.
    names = {name: {} for name in policy.denied_mcp_servers}
    names[policy.server_name] = {"url": str, "serverUrl": str} if oauth else {}
    servers = _metadata(config, {"mcpServers": names}).get("mcpServers") or {}
    server = servers.get(policy.server_name)
    registered = isinstance(server, dict)
    local_url = _server_url(server)
    resolved = policy.server_url or local_url
    stores = (
        [
            _store_status(root, store, policy, local_url, now)
            for store in ("antigravity-cli", "antigravity-acp", "antigravity")
        ]
        if oauth
        else []
    )
    order = ("valid", "expired", "unknown", "missing")
    best = min(stores, key=lambda s: order.index(s["token_status"]), default=None)
    token = best["token_status"] if best else "missing"
    state = "not_configured"
    if oauth and (policy.server_url or registered):
        state = "connected" if token == "valid" else "needs_reauth"
    elif not oauth and policy.server_url and (policy.api_key_configured or policy.headers):
        state = (
            "connected"
            if last_probe and last_probe.get("ok") and last_probe.get("tools_source") == "live_probe"
            else "configured"
        )
    warnings = []
    hint = ""
    if oauth and policy.enabled and not registered:
        warnings.append("本机 agy 尚未注册该 MCP 服务")
    if local_url and policy.server_url and local_url != policy.server_url:
        warnings.append("工作区地址与本机 MCP 配置不同，请核对所用服务")
    if not oauth and state == "connected":
        warnings.append("API Key 或请求头仅用于直连检测。IM 代回需要底座独立授权。")
    if state == "needs_reauth":
        hint = "请在本机 agy 中重新完成 MCP OAuth 授权，再刷新状态。"
        warnings.append("OAuth 授权已过期" if token == "expired" else "未检测到有效的 OAuth 授权元数据")
    if not policy.enabled:
        status = "disabled"
    elif not supported:
        status = "not_configured"
        warnings.append("请启动支持 EC 的 ACP 或 agy CLI 底座")
    elif state == "connected":
        status = "ready"
    elif state == "needs_reauth":
        status = "needs_reauth"
    else:
        status = "not_configured"
    if (
        oauth
        and protocol == "acp"
        and state != "not_configured"
        and not any(s["token_status"] == "valid" for s in stores[:2])
    ):
        warnings.append("ACP 对应目录未检测到有效的授权记录，请在本机核对")
    return {
        "twin_id": ws.workspace_id,
        "enabled": policy.enabled,
        "display_name": policy.display_name,
        "auth_type": policy.auth_type,
        "transport": policy.transport,
        "status": status,
        "connection_state": state,
        "server_name": policy.server_name,
        "server_url_configured": bool(policy.server_url),
        "resolved_server_configured": bool(resolved),
        "configured_server_url": policy.server_url,
        "resolved_server_url": resolved,
        "mcp_config_found": config.is_file(),
        "server_registered_in_agy": registered,
        "denied_servers_present_locally": [s for s in policy.denied_mcp_servers if s in servers],
        "token_status": token,
        "token_expires_at": best["expires_at"] if best else None,
        "token_stores": stores,
        "active_agent_id": aid,
        "active_agent_protocol": protocol,
        "ec_supported_by_active_agent": supported,
        "warnings": warnings,
        "reauth_hint": hint,
        "oauth_guide": {
            "managed_by": "agy",
            "agy_installed": bool(shutil.which("agy")),
            "reauth_commands": ["agy"],
            "steps": [
                "在运行 TwinForge 的本机终端启动 agy，在交互界面输入 /mcp。",
                f"选择 {policy.server_name}，核对服务地址后选择 Authenticate。若未列出该服务，请先在 agy 中配置。",
                "在浏览器完成授权，回到此处刷新授权状态并重新加载工具。",
            ],
        }
        if oauth
        else None,
        "last_probe": last_probe,
        "checked_at_ms": now_ms(),
    }


def public_enterprise_context_status(ws, active_agent, *, last_probe=None):
    """Keep the legacy keys, exposing only presence flags for private endpoints."""
    status = probe_enterprise_context_status(ws, active_agent, last_probe=last_probe)
    return {**status, "configured_server_url": "", "resolved_server_url": ""}
