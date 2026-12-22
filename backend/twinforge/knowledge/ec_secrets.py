"""Workspace-scoped write-only inputs. Keep credentials out of policy snapshots and prompts."""

import os
import re
import stat
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator

from twinforge.config import (
    Config,
    EnterpriseContextConfig,
    McpAuthType,
    McpHeaderName,
    McpServerName,
    McpToolName,
    McpTransport,
    atomic_write,
    digest,
    normalize_mcp_server_url,
)
from twinforge.storage import HostingError

MAX_PRIVATE_BYTES = 65536


def invalid(message):
    return HostingError(422, "INVALID_EC_CONFIG", message)


def _header_value(value: str) -> str:
    if re.search(r"[^\x20-\x7e]", value):
        raise ValueError("请求头和密钥只支持可打印 ASCII 字符")
    return value.strip()


class McpHeaderInput(Config):
    name: McpHeaderName
    value: str = Field("", max_length=1024, repr=False)
    sensitive: bool = True
    configured: bool | None = None
    masked_value: Literal["已设置", ""] = ""

    _validate_value = field_validator("value")(_header_value)


class EnterpriseContextUpdate(Config):
    enabled: bool | None = None
    display_name: str | None = None
    description: str | None = None
    server_name: McpServerName | None = None
    server_url: str | None = Field(None, max_length=512, repr=False)
    server_url_configured: bool | None = None
    transport: McpTransport | None = None
    auth_type: McpAuthType | None = None
    api_key_header: McpHeaderName | None = None
    api_key: str | None = Field(None, max_length=1024, repr=False)
    api_key_configured: bool | None = None
    clear_api_key: bool = False
    headers: list[McpHeaderInput] | None = Field(None, max_length=20, repr=False)
    allowed_mcp_servers: list[McpServerName] | None = None
    denied_mcp_servers: list[McpServerName] | None = None
    allowed_tools: list[McpToolName] | None = None
    denied_tools: list[McpToolName] | None = None
    max_calls_per_reply: int | None = None
    preferred_tool: McpToolName | None = None
    require_nested_payload_query: bool | None = None
    pass_server_in_acp_session: bool | None = None
    custom_guidance: str | None = None

    @field_validator("api_key")
    @classmethod
    def check_key(cls, value):
        return _header_value(value) if value else value

    @field_validator("server_url")
    @classmethod
    def check_url(cls, value):
        return normalize_mcp_server_url(value) if value else value


class ECTestInput(EnterpriseContextUpdate):
    use_saved: bool = True


class ECSecrets(Config):
    version: Literal[1] = 1
    binding: str = ""
    api_key: str = Field("", repr=False)
    headers: dict[str, str] = Field(default_factory=dict, repr=False)

    def private_values(self):
        values = set(self.headers.values())
        if self.api_key:
            values.add(self.api_key)
        for value in list(values):
            if value.lower().startswith(("bearer ", "basic ")):
                values.add(value.split(" ", 1)[1])
        return {v for v in values if v}

    def check_metadata(self, text):
        if any(secret in text for secret in self.private_values() if len(secret) >= 6):
            raise invalid("公开配置中不能包含请求头值或密钥")

    def outbound(self, policy: EnterpriseContextConfig):
        headers = dict(self.headers)
        if policy.auth_type == "api_key" and self.api_key:
            key = self.api_key
            if policy.api_key_header.lower() == "authorization" and not key.lower().startswith(
                "bearer "
            ):
                key = "Bearer " + key
            headers[policy.api_key_header] = key
        return headers


class ECSecretStore:
    def __init__(self, folder: Path):
        self.folder = folder
        self.path = folder / "ec_secrets.json"

    def _check(self):
        if any(p.is_symlink() for p in (self.path, *self.path.parents)):
            raise invalid("密钥文件与目录不能使用符号链接")

    def read(self):
        self._check()
        try:
            with os.fdopen(os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
                meta = os.fstat(f.fileno())
                if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or meta.st_mode & 0o077:
                    raise invalid("密钥文件应为本机私有普通文件，权限 0600")
                data = f.read(MAX_PRIVATE_BYTES + 1)
                if len(data) > MAX_PRIVATE_BYTES:
                    raise invalid("密钥文件过大")
                return ECSecrets.model_validate_json(data)
        except FileNotFoundError:
            return ECSecrets()
        except (OSError, ValueError):
            raise invalid("本机密钥无法读取，请检查文件与权限") from None

    def write(self, values: ECSecrets):
        self._check()
        try:
            if not (values.api_key or values.headers):
                self.path.unlink(missing_ok=True)
                return
            data = values.model_dump_json()
            if len(data.encode()) > MAX_PRIVATE_BYTES:
                raise invalid("密钥存储超出容量")
            self.folder.chmod(0o700)
            atomic_write(self.path, data)
        except OSError:
            raise HostingError(500, "EC_STORAGE_ERROR", "无法写入本机密钥文件") from None


def public_config(policy: EnterpriseContextConfig):
    data = policy.model_dump()
    # Endpoint paths can themselves be private. Preserve the v1.4 bare loopback origin.
    parsed = urlsplit(policy.server_url)
    if policy.server_url and (parsed.path or parsed.hostname not in ("localhost", "127.0.0.1", "::1")):
        data.update(server_url="", server_url_configured=True)
    return data


def merge_config(current: EnterpriseContextConfig, update: EnterpriseContextUpdate, saved: ECSecrets):
    fields = update.model_dump(
        include=set(EnterpriseContextConfig.model_fields) - {"headers", "api_key_configured"},
        exclude_none=True,
    )
    if update.server_url_configured and fields.get("server_url") == "":
        del fields["server_url"]
    merged = {**current.model_dump(), **fields}
    # Never replay a secret against a different URL (including another path on the same host),
    # a different authentication mode, or after a manual workspace.yaml edit.
    binding = digest(
        merged["server_url"],
        merged["auth_type"],
        merged["server_name"],
        merged["api_key_header"].lower(),
    )
    same = binding == saved.binding and merged["server_url"] == current.server_url
    key = "" if update.clear_api_key else update.api_key or ""
    if not key and not update.clear_api_key and current.api_key_configured:
        if not same or not saved.api_key:
            raise invalid("地址、服务或鉴权已变化，请重新填写或清除 API Key")
        key = saved.api_key
    if key and merged["auth_type"] != "api_key":
        raise invalid("请先清除 API Key 或选择 API-Key 认证")
    previous = {k.lower(): v for k, v in saved.headers.items()} if same else {}
    rows = update.headers if update.headers is not None else current.headers
    values = ECSecrets(binding=binding, api_key=key)
    for row in rows:
        value = getattr(row, "value", "") or previous.get(row.name.lower())
        if not value:
            raise invalid("请为新增或更换地址后的请求头填写值，或删除该行")
        values.headers[row.name] = _header_value(value)
    if (key or rows) and not merged["server_url"]:
        raise invalid("保存密钥或请求头时需要指定请求地址")
    if not (key or rows):
        values.binding = ""
    merged.update(api_key_configured=bool(key), headers=[{"name": row.name} for row in rows])
    policy = EnterpriseContextConfig.model_validate(merged)
    values.check_metadata(policy.model_dump_json())
    return policy, values
