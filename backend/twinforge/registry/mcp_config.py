"""Validate public metadata separately from write-only form/JSON credentials."""

import json
import re
from typing import Literal

from pydantic import Field, field_validator

from twinforge.config import (
    Config,
    McpHeaderName,
    SecretRef,
    Slug,
    _reject_secret,
    normalize_mcp_server_url,
)
from twinforge.knowledge.ec_secrets import McpHeaderInput, _header_value
from twinforge.storage import HostingError

from . import Entry, Scope
from .mcp_secrets import McpSecrets, binding, invalid


class JsonInput(Config):
    raw_json: str = Field(min_length=2, repr=False)
    selected_server: str | None = None


class McpUpsertInput(Config):
    id: Slug
    scope: Scope = "workspace"
    enabled: bool | None = None
    display_name: str | None = None
    description: str | None = None
    transport: Literal["streamable-http", "streamable_http", "sse", "stdio"] | None = None
    url: str | None = Field(None, max_length=2048)
    command: str | None = None
    args: list[str] | None = None
    env_refs: dict[Slug, SecretRef] | None = None
    auth_type: Literal["none", "bearer", "api_key", "oauth"] | None = None
    api_key_header: McpHeaderName | None = None
    bearer_token: str = Field("", max_length=4096, repr=False)
    api_key: str = Field("", max_length=4096, repr=False)
    headers: list[McpHeaderInput] | None = Field(None, max_length=20, repr=False)
    clear_secret: bool = False
    sync_to_agent_id: str | None = None
    include_secrets: bool = False
    imported: JsonInput | None = Field(None, repr=False)

    _clean = field_validator("bearer_token", "api_key")(_header_value)


class McpTestInput(McpUpsertInput):
    id: Slug = "preview"
    use_saved: bool = True


def merge(body: McpUpsertInput, current=None, saved=None):
    fields = body.model_dump(include=set(Entry.model_fields) - {"headers"}, exclude_none=True)
    public = current.model_dump() if current else {"kind": "mcp", "transport": "streamable-http"}
    public.update(fields)
    public["url"] = normalize_mcp_server_url(public.get("url", ""))
    auth = public.get("auth_type", "none")
    local = public["transport"] == "stdio"
    if local:
        if auth != "none" or public["url"]:
            raise invalid("本地命令仅支持环境变量引用，请移除远程配置")
    elif any(public.get(k) for k in ("command", "args", "env_refs")):
        raise invalid("远程服务不能设置本地启动参数")
    for arg in public.get("args", []):
        _reject_secret(arg)
        if re.search(
            r"(?i)--?[\w-]*(?:token|password|secret|api[-_]?key|authorization|cookie)(?:\s|=|$)", arg
        ):
            raise invalid("启动参数不能含密钥，请改用环境变量引用")
    for k in ("id", "display_name", "description", "command"):
        _reject_secret(public.get(k, ""))
    rows = body.headers if body.headers is not None else (current.headers if current else [])
    public["headers"] = [{"name": row.name} for row in rows]
    entry = Entry.model_validate(public)
    saved = saved or McpSecrets()
    same = current and binding(entry) == binding(current)
    imported = McpSecrets()
    if body.imported:
        _, original, imported = parse_json(body.imported)
        if not original or binding(original) != binding(entry):
            raise invalid("导入的鉴权信息只能用于原服务地址与鉴权方式")
    key = body.api_key or body.bearer_token or imported.api_key or imported.bearer_token
    if (body.api_key and auth != "api_key") or (body.bearer_token and auth != "bearer"):
        raise invalid("密钥与鉴权方式不匹配")
    if body.clear_secret:
        key = ""
    elif not key and current and current.secret_configured:
        if not same:
            raise invalid("地址或鉴权已变化，请重新输入或清除密钥")
        key = saved.api_key or saved.bearer_token
    values = McpSecrets(
        api_key=key if auth == "api_key" else "", bearer_token=key if auth == "bearer" else ""
    )
    entry.secret_configured = bool(key)
    previous = {k.lower(): v for k, v in saved.headers.items()} if same else {}
    reserved = (
        {"authorization"}
        if auth in ("oauth", "bearer")
        else {entry.api_key_header.lower()}
        if auth == "api_key"
        else set()
    )
    if local and rows:
        raise invalid("本地命令不支持请求头")
    for row in rows:
        name = row.name.lower()
        if name in reserved:
            raise invalid("请求头重复或与鉴权请求头冲突")
        reserved.add(name)
        value = getattr(row, "value", "") or imported.headers.get(row.name) or previous.get(name)
        if not value:
            raise invalid("请重新输入请求头值，或删除该行")
        values.headers[row.name] = value
    for value in saved.private_values() | values.private_values():
        if len(value) >= 6 and value in entry.model_dump_json():
            raise invalid("公开配置中不能包含密钥或请求头值")
    return entry, values


def _unique(pairs):
    if len(pairs) != len(dict(pairs)):
        raise invalid("JSON 中存在重复字段")
    return dict(pairs)


def _candidate(name, data):
    if not isinstance(data, dict):
        raise invalid()
    urls = [data[k] for k in ("url", "serverUrl", "httpUrl", "endpoint") if k in data]
    args = {
        "id": name,
        "display_name": data.get("displayName", name),
        "description": data.get("description", ""),
    }
    if "command" in data:
        if "env" in data and "env_refs" in data:
            raise invalid("请仅提供一组环境变量引用")
        if urls or data.get("headers"):
            raise invalid()
        args.update(
            transport="stdio",
            command=data["command"],
            args=data.get("args", []),
            env_refs=data.get("env", data.get("env_refs", {})),
        )
    else:
        if len(urls) != 1 or "env" in data or "args" in data:
            raise invalid()
        mode = str(data.get("transport", data.get("type", "http"))).lower().replace("_", "-")
        if mode in ("http", "streamablehttp"):
            mode = "streamable-http"
        headers = data.get("headers", {})
        if (
            not isinstance(headers, dict)
            or len(headers) > 20
            or len({k.lower() for k in headers}) != len(headers)
        ):
            raise invalid()
        auth = data.get("auth_type", data.get("authType"))
        if auth is not None:
            auth = str(auth).lower().replace("-", "_")
            auth = {"oauth2": "oauth", "apikey": "api_key"}.get(auth, auth)
        key_header = data.get("api_key_header", "X-API-Key")
        rows = []
        for k, v in headers.items():
            if not isinstance(v, str) or not v.strip():
                raise invalid()
            if (
                k.lower() == "authorization"
                and v.lower().startswith("bearer ")
                and auth in (None, "bearer")
            ):
                auth = "bearer"
                args["bearer_token"] = v[7:]
            elif k.lower() == str(key_header).lower() and auth in (None, "api_key"):
                auth = "api_key"
                args["api_key"] = v
            else:
                rows.append({"name": k, "value": v})
        args.update(
            transport=mode,
            url=urls[0],
            auth_type=auth or "none",
            api_key_header=key_header,
            headers=rows,
        )
    return merge(McpUpsertInput(**args))


def parse_json(body: JsonInput):
    try:
        raw = json.loads(body.raw_json, object_pairs_hook=_unique)
        if not isinstance(raw, dict):
            raise invalid()
        servers = raw.get("mcpServers")
        if servers is None:
            servers = {raw.get("id", raw.get("name", "mcp")): raw}
        if not isinstance(servers, dict) or not 1 <= len(servers) <= 64:
            raise invalid("请提供 1 至 64 个服务")
        parsed = {k: _candidate(k, v) for k, v in servers.items()}
    except (ValueError, TypeError, RecursionError):
        raise invalid("请检查服务标识、地址、请求头和 JSON 格式，env 仅支持 ${VAR} 引用") from None
    result = {
        "candidates": [
            {
                "name": k,
                "transport": e.transport,
                "auth_type": e.auth_type,
                "header_count": len(e.headers),
            }
            for k, (e, _) in parsed.items()
        ],
        "recommended_server": next(iter(parsed)),
    }
    if not body.selected_server and len(parsed) > 1:
        return result, None, None
    name = body.selected_server or next(iter(parsed))
    if name not in parsed:
        raise HostingError(422, "INVALID_MCP_CONFIG", "所选服务不存在")
    entry, values = parsed[name]
    result.update(selected_server=name, config=entry.model_dump())
    return result, entry, values
