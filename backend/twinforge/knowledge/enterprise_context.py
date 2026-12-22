"""Shared read-only EC policy, agent isolation and public status."""

import json
import re
from pathlib import Path

from twinforge.config import EnterpriseContextConfig, Workspace, atomic_write, digest
from twinforge.storage import now_ms

from .ec_oauth import empty_status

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
    return bool(agent_id and protocol)


def build_acp_mcp_servers(policy: EnterpriseContextConfig | None):
    # pass_server_in_acp_session remains a legacy config field. EC runs in the workspace.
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
    if (
        server.lower() == "contextui"
        or server in policy.denied_mcp_servers
        or server not in policy.allowed_mcp_servers
    ):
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
    deny = ["Bash", "Edit", "Write", "mcp(*)", *_mcp_rules(policy.denied_mcp_servers)]
    return {"permissions": {"allow": [], "deny": deny}}


def write_agy_mcp_settings(directory: Path, settings: dict) -> Path:
    data = json.dumps(settings, sort_keys=True, separators=(",", ":"))
    permissions = settings.get("permissions")
    if (
        set(settings) != {"permissions"}
        or not isinstance(permissions, dict)
        or set(permissions) != {"allow", "deny"}
        or permissions["allow"] != []
        or not isinstance(permissions["deny"], list)
        or "mcp(*)" not in permissions["deny"]
        or re.search(r"(?i)bearer|authorization|api[_-]?key|secret|token|password|cookie", data)
    ):
        raise ValueError("无效的 MCP 权限设置")
    path = directory / f"settings-{digest(data)[:12]}.json"
    atomic_write(path, data)
    return path


def probe_enterprise_context_status(
    ws: Workspace, active_agent=None, *, running_agents=None, oauth=None, last_probe=None
):
    policy = ws.enterprise_context
    if running_agents is None:
        running_agents = (
            active_agent if isinstance(active_agent, list) else ([active_agent] if active_agent else [])
        )
    active_agent = next(iter(running_agents), None)
    ids = [agent.get("id") or agent.get("agent_id") for agent in running_agents]
    aid = (active_agent or {}).get("id") or (active_agent or {}).get("agent_id")
    protocol = (active_agent or {}).get("protocol")
    supported = any(supports_ec(key, agent.get("protocol")) for key, agent in zip(ids, running_agents))
    state = "not_configured"
    token = "missing"
    warnings = []
    hint = ""
    auth = None
    if policy.auth_type == "oauth":
        auth = oauth.public_status(policy) if oauth else empty_status(policy)
        state = auth["state"]
        if state == "authorized":
            state, token = "connected", "valid"
        elif state == "expired":
            state, token = "needs_reauth", "expired"
            hint = "OAuth 授权已过期，请点击「重新授权」完成登录。"
        elif state == "unauthorized":
            hint = "尚未完成 OAuth 授权，请点击「发起 OAuth 授权」完成登录。"
    elif policy.server_url and (policy.api_key_configured or policy.headers):
        state = "connected" if last_probe and last_probe.get("ok") else "configured"

    if not policy.enabled:
        status = "disabled"
    elif not policy.server_url:
        status = "not_configured"
    elif not supported:
        status = "not_configured"
        warnings.append("请先启动一个运行中的 Agent 底座")
    elif state in ("configured", "connected"):
        status = "ready"
    else:
        status = "needs_reauth" if auth else "not_configured"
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
        "resolved_server_configured": bool(policy.server_url),
        "configured_server_url": policy.server_url,
        "resolved_server_url": policy.server_url,
        "token_status": token,
        "token_expires_at": auth["expires_at"] if auth else None,
        "oauth": auth,
        "running_agent_ids": ids,
        "running_agents_count": len(ids),
        "active_agent_id": aid,
        "active_agent_protocol": protocol,
        "ec_supported_by_active_agent": supported,
        "warnings": warnings,
        "reauth_hint": hint,
        "last_probe": last_probe,
        "checked_at_ms": now_ms(),
    }


def public_enterprise_context_status(ws, active_agent, *, oauth=None, last_probe=None):
    status = probe_enterprise_context_status(ws, active_agent, oauth=oauth, last_probe=last_probe)
    return {**status, "configured_server_url": "", "resolved_server_url": ""}
