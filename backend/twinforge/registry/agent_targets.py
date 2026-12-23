"""Supported host layouts and incremental, single-server MCP sync."""

import hashlib
import json
import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

import tomli_w

from twinforge.agents.probe import NAMES
from twinforge.connectors.cli_manager import real_user_home
from twinforge.privacy import redact
from twinforge.storage import HostingError, now_ms

from . import server_config
from .files import encode, read_bytes, write_bytes
from .mcp_secrets import invalid

AGENT_IDS = (*NAMES, "cursor", "openclaw")


@dataclass(frozen=True)
class AgentTarget:
    id: str
    config: Path | None = None
    key: str = "mcpServers"
    compat_config: Path | None = None
    primary: Path | None = None
    compat: tuple[Path, ...] = ()


def agent_target(agent_id, custom=()):
    aid = "claude-code" if agent_id == "claude" else agent_id
    if aid not in (*AGENT_IDS, *custom) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", aid):
        raise HostingError(404, "UNKNOWN_AGENT", "未知 Agent")
    if aid in ("mock", "qwenwork-ma"):
        return AgentTarget(aid)
    override = os.getenv("TWINFORGE_AGENT_TARGETS_HOME")
    home = Path(override).absolute() if override else real_user_home()

    def directory(var, default):
        value = os.getenv(var)
        if not override and value:
            return Path(value).expanduser().absolute()
        return home / default

    shared = home / ".agents/skills"
    if aid == "claude-code":
        return AgentTarget(
            aid,
            home / ".claude.json",
            compat_config=home / ".claude/.mcp.json",
            primary=directory("CLAUDE_CONFIG_DIR", ".claude") / "skills",
        )
    if aid == "agy":
        folder = home / ".gemini/antigravity"
        return AgentTarget(
            aid,
            folder / "mcp_config.json",
            compat_config=home / ".agents/mcp.json",
            primary=shared,
            compat=(folder / "skills",),
        )
    layouts = {
        "codex": (directory("CODEX_HOME", ".codex"), "config.toml", "mcp_servers"),
        "opencode": (directory("OPENCODE_CONFIG_DIR", ".config/opencode"), "opencode.json", "mcp"),
        "hermes": (directory("HERMES_HOME", ".hermes"), "mcp.json", "mcpServers"),
        "cursor": (home / ".cursor", "mcp.json", "mcpServers"),
        "openclaw": (home / ".openclaw", "mcp.json", "mcpServers"),
    }
    if aid in layouts:
        folder, name, key = layouts[aid]
        return AgentTarget(aid, folder / name, key, primary=folder / "skills", compat=(shared,))
    return AgentTarget(aid, home / f".{aid}/mcp.json", primary=shared)


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def _read(path, key):
    raw = read_bytes(path, 8 * 1024 * 1024)
    try:
        if raw is None:
            return {}
        data = (
            tomllib.loads(raw.decode())
            if path.suffix == ".toml"
            else json.loads(raw, object_pairs_hook=_unique)
        )
        if isinstance(data, dict) and isinstance(data.get(key, {}), dict):
            return data
    except (ValueError, RecursionError):
        pass
    raise invalid("本机 MCP 配置无法解析，已保留原文件")


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()


def _write(path, data):
    raw = tomli_w.dumps(data).encode() if path.suffix == ".toml" else encode(data)
    if len(raw) > 8 * 1024 * 1024:
        raise invalid("本机配置文件过大")
    write_bytes(path, raw)


class AgentMcp:
    def __init__(self, home, target, twin_id, vaults):
        self.vaults = vaults
        self.revisions = {}
        self.twin_id = twin_id
        self.target = target
        self.path = home / "registry/agent_sync_state.json"
        self.state = _read(self.path, "mcp_sync")
        self.managed = self.state.setdefault("mcp_sync", {}).setdefault(target.id, {})
        if not isinstance(self.managed, dict):
            raise invalid()
        self.files = {p: _read(p, target.key) for p in (target.config, target.compat_config) if p}
        self.locations = {}
        for p, data in self.files.items():
            for uid in data.get(target.key, {}):
                self.locations.setdefault(uid, p)

    def require_support(self):
        if not self.target.config:
            raise HostingError(409, "AGENT_MCP_SYNC_UNSUPPORTED", "当前 Agent 不支持本机 MCP 配置同步")

    def revision(self, entry):
        if entry.scope not in self.revisions:
            self.revisions[entry.scope] = self.vaults[entry.scope].records()
        return fingerprint(self.revisions[entry.scope].get(entry.id))

    def status(self, uid, entry=None):
        path = self.locations.get(uid)
        if not path:
            return "not_synced"
        record = self.managed.get(uid)
        if not isinstance(record, dict) or record.get("config_path") != str(path):
            return "external"
        current = self.files[path][self.target.key][uid]
        if (
            not entry
            or record.get("scope") != entry.scope
            or record.get("workspace") != self.workspace(entry)
        ):
            return "outdated"
        if record.get("config_hash") != fingerprint(current) or record.get("entry_hash") != fingerprint(
            entry.model_dump()
        ):
            return "outdated"
        if record.get("secret_revision") and self.revision(entry) != record["secret_revision"]:
            return "outdated"
        return "synced"

    def workspace(self, entry):
        return self.twin_id if entry.scope == "workspace" else None

    def items(self, entries):
        seen = set()
        for entry in entries:
            uid = entry.id
            seen.add(uid)
            yield {
                **entry.model_dump(),
                "sync_status": self.status(uid, entry),
                "config_path": str(self.locations.get(uid, "")),
            }
        for uid, path in self.locations.items():
            if uid in seen or redact(uid) != uid or not re.fullmatch(r"[\w.-]{1,128}", uid):
                continue
            data = self.files[path][self.target.key][uid]
            if not isinstance(data, dict):
                continue
            transport = (
                "stdio"
                if "command" in data
                else "sse"
                if data.get("type") == "sse"
                else "streamable-http"
            )
            yield {
                "id": uid,
                "display_name": uid,
                "transport": transport,
                "auth_type": None,
                "config_path": str(path),
                "sync_status": self.status(uid),
                "unregistered": True,
            }

    def _commit(self, path):
        previous = read_bytes(path, 8 * 1024 * 1024)
        _write(path, self.files[path])
        try:
            _write(self.path, self.state)
        except BaseException:
            if previous is None:
                path.unlink(missing_ok=True)
            else:
                write_bytes(path, previous)
            raise

    def sync(self, entry, values):
        self.require_support()
        path = self.target.config
        config = server_config(self.target.id, entry)
        if values and entry.auth_type != "oauth":
            headers = values.outbound(entry)
            if headers:
                config["http_headers" if self.target.id == "codex" else "headers"] = headers
        uid = entry.id
        self.files[path].setdefault(self.target.key, {})[uid] = config
        self.managed[uid] = {
            "scope": entry.scope,
            "workspace": self.workspace(entry),
            "config_hash": fingerprint(config),
            "entry_hash": fingerprint(entry.model_dump()),
            "secret_revision": self.revision(entry) if values and values.private_values() else None,
            "synced_at_ms": now_ms(),
            "config_path": str(path),
        }
        self._commit(path)
        return {
            "ok": True,
            "agent_id": self.target.id,
            "mcp_id": uid,
            "config_path": str(path),
            "sync_status": "synced",
        }

    def remove(self, uid, allow_external=False):
        self.require_support()
        path = self.locations.get(uid)
        if not path:
            raise HostingError(404, "MCP_NOT_FOUND", "本机未找到此 MCP 服务")
        if self.status(uid) == "external" and not allow_external:
            raise HostingError(409, "EXTERNAL_MCP_CONFIRM_REQUIRED", "此服务由外部配置，确认后才能移除")
        del self.files[path][self.target.key][uid]
        self.managed.pop(uid, None)
        self._commit(path)
        return {"ok": True, "agent_id": self.target.id, "mcp_id": uid, "removed": True}
