import json
import re
from pathlib import Path
from typing import Literal

import tomli_w
import yaml
from pydantic import Field, TypeAdapter, field_validator, model_validator

from twinforge.config import (
    AgentName,
    Config,
    McpHeaderMeta,
    McpHeaderName,
    SecretRef,
    Slug,
    save_yaml,
    validate_mcp_endpoint,
)
from twinforge.privacy import redact

from .files import guard

Scope = Literal["global", "workspace"]


class Entry(Config):
    id: Slug
    kind: Literal["mcp", "skill"]
    enabled: bool = True
    scope: Scope = "workspace"
    description: str = Field("", max_length=400)
    display_name: str = Field("", max_length=120)
    auth_type: Literal["none", "bearer", "api_key", "oauth"] = "none"
    api_key_header: McpHeaderName = "X-API-Key"
    secret_configured: bool = False
    headers: list[McpHeaderMeta] = Field(default_factory=list, max_length=20)
    transport: Literal["stdio", "sse", "streamable-http"] = "stdio"
    command: str = Field("", pattern=r"^[a-zA-Z0-9_./+-]*$")
    args: list[str] = Field(default_factory=list)
    url: str = ""
    env_refs: dict[Slug, SecretRef] = Field(default_factory=dict)
    instructions: str = Field("", max_length=16000)

    @field_validator("transport", mode="before")
    @classmethod
    def normalize_transport(cls, value):
        return "streamable-http" if value == "streamable_http" else value

    @model_validator(mode="after")
    def check(self):
        if self.kind == "mcp":
            if self.transport == "stdio" and not self.command:
                raise ValueError("需要启动命令")
            if self.transport != "stdio" and not self.url:
                raise ValueError("需要服务地址")
        elif not (self.description or self.instructions):
            raise ValueError("请提供技能说明")
        if self.url and not re.fullmatch(r"https?://[\w.\-:\[\]]+(?:/[\w./-]*)?", self.url):
            validate_mcp_endpoint(self.url)
        for v in [
            self.display_name,
            *self.args,
            self.command,
            self.description,
            self.instructions,
            self.url,
        ]:
            if redact(v) != v or re.search(
                r"(?i)(?:bearer\s+|(?:token|password|secret|api[_-]?key|cookie)\s*[:=]|(?:sk-|xox[bp]-)[\w-]+|^[a-zA-Z0-9_-]{32,}$|^--?(?:token|password|secret|api-key)$)",
                v,
            ):
                raise ValueError("凭据仅可通过 env_refs 引用")
        return self


class Registry:
    def __init__(self, global_dir: Path, workspace_dir: Path):
        self.paths = {
            "global": global_dir / "registry/entries.yaml",
            "workspace": workspace_dir / "registry/entries.yaml",
        }

    def list(self, scope=None):
        if scope is None:
            return self.list("global") + self.list("workspace")
        path = self.paths[scope]
        guard(path)
        return (
            TypeAdapter(list[Entry]).validate_python(yaml.safe_load(path.read_text()) or [])
            if path.exists()
            else []
        )

    def get(self, uid, scope):
        for item in self.list(scope):
            if item.id == uid:
                return item
        raise ValueError("注册项不存在")

    def put(self, item, create=False):
        entries = self.list(item.scope)
        exists = any(e.id == item.id for e in entries)
        if create and exists:
            raise ValueError("同一作用域内标识已存在")
        if not create and not exists:
            raise ValueError("注册项不存在")
        items = [item if old.id == item.id else old for old in entries]
        if create:
            items.append(item)
        self.save(item.scope, items)
        return item

    def remove(self, uid, scope):
        self.get(uid, scope)
        self.save(scope, [e for e in self.list(scope) if e.id != uid])

    def save(self, scope, items):
        guard(self.paths[scope])
        save_yaml(self.paths[scope], [e.model_dump() for e in items])


def server_config(target, e):
    local = e.transport == "stdio"
    if target == "opencode":
        config = (
            {"type": "local", "command": [e.command, *e.args], "environment": e.env_refs}
            if local
            else {"type": "remote", "url": e.url}
        )
    elif target == "codex":
        config = {"command": e.command, "args": e.args, "env": e.env_refs} if local else {"url": e.url}
    else:
        config = (
            {"command": e.command, "args": e.args, "env": e.env_refs}
            if local
            else {"type": "http" if e.transport == "streamable-http" else "sse", "url": e.url}
        )
    return config


class ProjectionCompiler:
    def compile(self, target: AgentName, entries: list[Entry]):
        # Workspace definitions, including explicit disablement, shadow global defaults.
        merged = {e.id: e for e in sorted(entries, key=lambda e: e.scope == "workspace")}
        servers = {}
        skills = []
        files = {}
        for e in merged.values():
            if not e.enabled:
                continue
            if e.kind == "skill":
                skills.append(e)
                continue
            servers[e.id] = server_config(target, e)
        if target == "codex":
            files["config.toml"] = tomli_w.dumps(
                {"mcp_servers": servers, "sandbox_mode": "read-only", "approval_policy": "never"}
            )
        else:
            path = {
                "agy": "agent-settings.json",
                "claude-code": ".mcp.json",
                "opencode": "opencode.json",
            }.get(target, "mcp.json")
            config = {"mcpServers": servers}
            if target == "agy":
                config["permissions"] = {"deny": ["Bash", "Edit", "Write"]}
            if target == "opencode":
                config = {"mcp": servers, "permission": {"edit": "deny", "bash": "deny"}}
            files[path] = json.dumps(config, ensure_ascii=False, indent=2)
        directory = {
            "claude-code": ".claude/skills",
            "opencode": ".opencode/skills",
            "codex": ".agents/skills",
            "agy": "skills",
        }.get(target)
        if directory:
            for s in skills:
                meta = yaml.safe_dump(
                    {"name": s.id, "description": s.description}, sort_keys=False, allow_unicode=True
                )
                files[f"{directory}/{s.id}/SKILL.md"] = f"---\n{meta}---\n{s.instructions}"
        if target == "codex" or not directory:
            files["AGENTS.md"] = "\n".join(
                f"- {s.id} · {s.description}\n{s.instructions}" for s in skills
            )
        return {"target": target, "files": files}
