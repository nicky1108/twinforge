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
from .files import MAX_AGENT_CONFIG, encode, open_target, read_bytes, write_bytes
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
    trusted_root: Path | None = None


def agent_target(agent_id, custom=()):
    aid = "claude-code" if agent_id == "claude" else agent_id
    if aid not in (*AGENT_IDS, *custom) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", aid):
        raise HostingError(404, "UNKNOWN_AGENT", "未知 Agent")
    if aid in ("mock", "qwenwork-ma"):
        return AgentTarget(aid)
    override = os.getenv("TWINFORGE_AGENT_TARGETS_HOME")
    try:
        # Keep the original HOME prefix for absolute link hops. Sync records and
        # skill paths still use the canonical home across changes of alias.
        root = Path(override or os.getenv("HOME") or real_user_home()).expanduser().absolute()
        home = root.resolve()
    except (RuntimeError, OSError):
        raise invalid("无法解析本机 Agent 配置目录") from None

    def configured_directory(var):
        if not override and var and (value := os.getenv(var)):
            # Keep aliases and any ".." components visible to guard().
            return Path(value).expanduser().absolute()
        return None

    shared = home / ".agents/skills"
    if aid == "claude-code":
        return AgentTarget(
            aid,
            home / ".claude.json",
            trusted_root=root,
            compat_config=home / ".claude/.mcp.json",
            primary=(configured_directory("CLAUDE_CONFIG_DIR") or home / ".claude") / "skills",
        )
    if aid == "agy":
        folder = home / ".gemini/antigravity"
        return AgentTarget(
            aid,
            folder / "mcp_config.json",
            trusted_root=root,
            compat_config=home / ".agents/mcp.json",
            primary=shared,
            compat=(folder / "skills",),
        )
    layouts = {
        "codex": ("CODEX_HOME", ".codex", "config.toml", "mcp_servers"),
        "opencode": ("OPENCODE_CONFIG_DIR", ".config/opencode", "opencode.json", "mcp"),
        "hermes": ("HERMES_HOME", ".hermes", "mcp.json", "mcpServers"),
        "cursor": (None, ".cursor", "mcp.json", "mcpServers"),
        "openclaw": (None, ".openclaw", "mcp.json", "mcpServers"),
    }
    if aid in layouts:
        var, default, name, key = layouts[aid]
        configured = configured_directory(var)
        folder = configured or home / default
        return AgentTarget(
            aid,
            folder / name,
            key,
            trusted_root=configured or root,
            primary=folder / "skills",
            compat=(shared,),
        )
    return AgentTarget(aid, home / f".{aid}/mcp.json", trusted_root=root, primary=shared)


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def _read(path, key, **access):
    raw = read_bytes(path, MAX_AGENT_CONFIG, **access)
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


def _write(path, data, *, target=None):
    raw = tomli_w.dumps(data).encode() if path.suffix == ".toml" else encode(data)
    if len(raw) > MAX_AGENT_CONFIG:
        raise invalid("本机配置文件过大")
    if target is None:
        write_bytes(path, raw)
    else:
        target.write(raw)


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
        # The trusted Agent root can contain TwinForge itself. Protect both data
        # homes and the real locations of the workspace tree and registry folders.
        self._config_access = {
            "allow_symlink_under": target.trusted_root,
            "excluded_roots": (
                home,
                Path.home() / ".twinforge",
                home / "workspaces",
                *(vault.folder for vault in vaults.values()),
            ),
        }
        self.files = {
            p: _read(p, target.key, **self._config_access)
            for p in (target.config, target.compat_config)
            if p
        }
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
        with open_target(path, create=True, **self._config_access) as target:
            previous = target.read(MAX_AGENT_CONFIG)
            _write(path, self.files[path], target=target)
            try:
                # Do not publish a successful sync for a redirected configuration.
                with open_target(path, **self._config_access) as current:
                    if current is None:
                        raise invalid("本机 MCP 配置目标已改变")
                    current.verify(target.written)
                _write(self.path, self.state)
            except BaseException:
                target.rollback(previous)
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
