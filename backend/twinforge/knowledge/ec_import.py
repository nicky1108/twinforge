"""Parse user-supplied remote MCP entries without opening any agent configuration."""

import json
import re
from dataclasses import dataclass

from pydantic import Field

from twinforge.config import Config, EnterpriseContextConfig, _reject_secret
from twinforge.storage import HostingError

from .ec_secrets import MAX_PRIVATE_BYTES, ECSecrets, EnterpriseContextUpdate, invalid

_URLS = ("url", "serverUrl", "httpUrl", "endpoint")
_UNSUPPORTED = "EC 连接器仅支持远程 Streamable HTTP / SSE 服务，不支持本地命令行 MCP"


class ECImport(Config):
    raw_json: str = Field(min_length=2, max_length=MAX_PRIVATE_BYTES, repr=False)
    selected_server: str | None = Field(None, max_length=120)


def _object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise invalid("JSON 中存在重复字段")
    return result


@dataclass
class Candidate:
    name: str
    update: EnterpriseContextUpdate
    mapped: bool
    warning: str
    priority: int

    def preview(self):
        data = self.update.model_dump(
            exclude_none=True, exclude={"server_url", "api_key", "headers", "clear_api_key"}
        )
        return {
            **data,
            "name": self.name,
            "header_count": len(self.update.headers),
            "header_names": [row.name for row in self.update.headers],
            "mapped_from_denied": self.mapped,
            "warning": self.warning,
        }


def _candidate(name, entry, policy):
    if not isinstance(name, str) or not name.strip() or len(name) > 120 or re.search(r"[\r\n]", name):
        raise invalid("请检查服务名称")
    _reject_secret(name)
    addresses = [entry[k] for k in _URLS if k in entry]
    if len(addresses) != 1 or not isinstance(addresses[0], str) or not addresses[0].strip():
        raise invalid("每个远程服务须提供一个请求地址")
    transport = str(entry.get("transport", entry.get("type", "http"))).lower()
    transport = transport.replace("-", "").replace("_", "")
    if transport not in ("streamablehttp", "http", "sse"):
        raise invalid(_UNSUPPORTED)
    headers = entry.get("headers", {})
    if not isinstance(headers, dict) or any(
        not isinstance(v, str) or not v.strip() for v in headers.values()
    ):
        raise invalid("headers 必须是非空值的键值对对象")
    auth = entry.get("authType", entry.get("auth_type"))
    if auth is None:
        auth = (
            "api_key" if any(k.lower() in ("authorization", "x-api-key") for k in headers) else "oauth"
        )
    if not isinstance(auth, str) or auth.lower().replace("-", "_") not in (
        "api_key",
        "apikey",
        "oauth",
        "oauth2",
    ):
        raise invalid("未知鉴权方式")
    lower = name.lower()
    denied = {s.lower() for s in policy.denied_mcp_servers}
    mapped = lower in denied or lower == "contextui"
    valid = re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", name)
    server = policy.server_name if mapped or not valid else name
    if server.lower() == "contextui":
        server = "ec-oauth"
    warning = ""
    if mapped:
        warning = f"{name} 属于黑名单，连接已映射到 {server}，原服务仍隔离。"
    elif not valid:
        warning = f"已使用 {server} 作为 MCP 服务标识，原名称用作显示名称。"
    elif server not in policy.allowed_mcp_servers:
        warning = "该服务未在白名单中，导入不会自动放行。"
    update = EnterpriseContextUpdate(
        server_name=server,
        server_url=addresses[0],
        display_name=entry.get("displayName", "千问办公 EC" if mapped else name),
        description=entry.get("description", ""),
        transport="sse" if transport == "sse" else "streamable_http",
        auth_type="oauth" if auth.lower().startswith("oauth") else "api_key",
        headers=[{"name": k, "value": v} for k, v in headers.items()],
        clear_api_key=True,
    )
    # Validate display fields and duplicate header names before previewing them.
    EnterpriseContextConfig(
        display_name=update.display_name,
        description=update.description,
        headers=[{"name": h.name} for h in update.headers],
    )
    if mapped and lower == "contextui":
        update.denied_mcp_servers = list(dict.fromkeys([*policy.denied_mcp_servers, "contextui"]))
        update.allowed_mcp_servers = [n for n in policy.allowed_mcp_servers if n.lower() != "contextui"]
    priority = (
        0
        if name == policy.server_name
        else 1
        if lower == "ec-oauth"
        else 2
        if not mapped and ("ec" in lower or "enterprise" in lower)
        else 3
        if lower == "contextui"
        else 4
    )
    candidate = Candidate(name, update, mapped, warning, priority)
    ECSecrets(headers=headers).check_metadata(json.dumps(candidate.preview(), ensure_ascii=False))
    return candidate


def parse_import(body: ECImport, policy: EnterpriseContextConfig, *, save=False):
    try:
        if len(body.raw_json.encode()) > MAX_PRIVATE_BYTES:
            raise invalid("JSON 不能超过 64 KiB")
        data = json.loads(body.raw_json, object_pairs_hook=_object)
        if not isinstance(data, dict):
            raise invalid("请粘贴 mcpServers 或单个服务对象")
        if "mcpServers" in data:
            entries = data["mcpServers"]
        elif any(key in data for key in (*_URLS, "command", "args")):
            entries = {data.get("name", policy.server_name): data}
        else:
            entries = data
        if not isinstance(entries, dict) or not entries or len(entries) > 64:
            raise invalid("请提供 1 至 64 个服务")
        candidates = []
        for name, entry in entries.items():
            if not isinstance(entry, dict):
                raise invalid("请检查 MCP 服务条目")
            if "command" in entry or "args" in entry:
                raise invalid(_UNSUPPORTED)
            candidates.append(_candidate(name, entry, policy))
        candidates.sort(key=lambda c: c.priority)
    except (RecursionError, TypeError, ValueError):
        raise invalid("JSON 格式、服务名称、请求地址或请求头无效，请检查输入") from None
    preview = {
        "candidates": [c.preview() for c in candidates],
        "recommended_server": candidates[0].name,
    }
    if len(candidates) > 1 and body.selected_server is None:
        if save:
            raise HostingError(409, "MULTIPLE_SERVERS_FOUND", "请选择要导入的服务", **preview)
        return preview
    selected = next(
        (c for c in candidates if body.selected_server is None or c.name == body.selected_server), None
    )
    if not selected:
        raise invalid("所选服务不存在")
    if save:
        return selected.update
    return {
        **preview,
        "selected_server": selected.name,
        "config": selected.preview(),
        "warning": selected.warning,
    }
