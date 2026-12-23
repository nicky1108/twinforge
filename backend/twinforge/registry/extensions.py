"""Workspace-facing registry operations and aggregate host inventory."""

import asyncio

from twinforge.storage import HostingError

from .agent_targets import AGENT_IDS, AgentMcp, agent_target
from .files import read_bytes, write_bytes
from .mcp_config import merge
from .mcp_oauth import McpOAuthManager
from .mcp_probe import policy, probe
from .mcp_secrets import Vault, binding
from .skills import SkillLibrary
from .skills_hub import SkillsHub


class Extensions:
    def __init__(self, runtime):
        self.runtime = runtime
        self.registry = runtime.registry
        self.home = runtime.settings.home
        self.twin_id = runtime.ws.workspace_id
        self.hub = SkillsHub()
        self.library = SkillLibrary(self.home, self.registry)
        self.vaults = {k: Vault(self.home, v.parent) for k, v in self.registry.paths.items()}
        self.managers = {}
        self.probes = {}
        self.probe_lock = asyncio.Lock()

    def updated(self, agent_id=None):
        self.runtime.publish(
            {"type": "agent_extensions_updated", "twin_id": self.twin_id, "agent_id": agent_id}
        )

    def target(self, aid):
        return agent_target(aid, self.runtime.hosting.probe.results)

    def agent(self, aid):
        return AgentMcp(self.home, self.target(aid), self.twin_id, self.vaults)

    def summary(self):
        entries = self.registry.list()
        library = self.library.list()
        skills = {e.id: e for e in entries if e.kind == "skill"}
        mcps = [e for e in entries if e.kind == "mcp"]
        items = {}
        cache = {}
        for aid in dict.fromkeys((*AGENT_IDS, *self.runtime.hosting.probe.results)):
            target = self.target(aid)
            item = {
                "supports_mcp_sync": bool(target.config),
                "supports_skills_install": bool(target.primary),
                "mcp_synced_count": 0,
                "mcp_external_count": 0,
                "skills_installed_count": 0,
            }
            items[aid] = item
            if not target.primary:
                continue
            try:
                counts = self.library.scan_agent_skills(
                    target, library=library, entries=skills, cache=cache
                )["counts"]
                item["skills_installed_count"] = counts["installed"] + counts["external"]
            except (HostingError, OSError):
                item["skills_error"] = True
            try:
                rows = list(self.agent(aid).items(mcps))
                item["mcp_synced_count"] = sum(row["sync_status"] == "synced" for row in rows)
                item["mcp_external_count"] = sum(row["sync_status"] == "external" for row in rows)
            except (HostingError, OSError):
                item["mcp_error"] = True
        return {"twin_id": self.twin_id, "items": items}

    def manager(self, scope, uid):
        key = (scope, uid)
        if key not in self.managers:

            def updated(_):
                self.probes.pop(key, None)
                self.updated()

            self.managers[key] = McpOAuthManager(
                self.vaults[scope],
                uid,
                workspace=self.twin_id,
                current_policy=lambda: policy(self.mcp(scope, uid)),
                on_update=updated,
            )
        return self.managers[key]

    def mcp(self, scope, uid):
        item = next((e for e in self.registry.list(scope) if e.id == uid and e.kind == "mcp"), None)
        if not item:
            raise HostingError(404, "MCP_NOT_FOUND", "MCP 服务不存在")
        return item

    def public(self, entry):
        key = (entry.scope, entry.id)
        data = entry.model_dump()
        if entry.auth_type == "oauth":
            data["oauth"] = self.manager(*key).public_status(policy(entry))
        if key in self.probes and self.probes[key][0] == entry:
            data["last_probe"] = self.probes[key][1]
        return data

    def mcps(self, aid):
        agent = self.agent(aid)
        entries = [e for e in self.registry.list() if e.kind == "mcp"]
        public = {(e.scope, e.id): self.public(e) for e in entries}
        items = [
            {**public.get((row.get("scope"), row["id"]), {}), **row} for row in agent.items(entries)
        ]
        return {
            "twin_id": self.twin_id,
            "agent_id": agent.target.id,
            "supports_mcp_sync": bool(agent.target.config),
            "config_path": str(agent.target.config or ""),
            "items": items,
        }

    def _save(self, scope, uid, mutate, values=None, entry=None):
        vault = self.vaults[scope]
        before = read_bytes(vault.path, private=True)
        vault.write(uid, entry, values)
        try:
            mutate()
        except BaseException:
            if before is None:
                vault.path.unlink(missing_ok=True)
            else:
                write_bytes(vault.path, before)
            raise
        self.probes.pop((scope, uid), None)
        self.updated()

    async def upsert(self, body, create):
        scope, uid = body.scope, body.id
        old = None if create else self.mcp(scope, uid)
        if create and any(e.id == uid for e in self.registry.list(scope)):
            raise HostingError(409, "ENTRY_EXISTS", "同一作用域内标识已存在")
        if body.sync_to_agent_id:
            self.agent(body.sync_to_agent_id).require_support()
        entry, values = merge(body, old, self.vaults[scope].read(old) if old else None)
        if old and old.auth_type == "oauth" and binding(old) != binding(entry):
            await self.manager(scope, uid).clear()
        self._save(scope, uid, lambda: self.registry.put(entry, create=create), values, entry)
        result = {"item": self.public(entry)}
        if body.sync_to_agent_id:
            result["sync"] = self.sync(self.agent(body.sync_to_agent_id), entry, body.include_secrets)
        return result

    def sync(self, agent, entry, include_secrets):
        values = (
            self.vaults[entry.scope].read(entry)
            if include_secrets and entry.auth_type != "oauth"
            else None
        )
        result = agent.sync(entry, values)
        self.updated(agent.target.id)
        return result

    async def remove(self, scope, uid):
        old = self.registry.get(uid, scope)
        if old.kind == "skill":
            self.registry.remove(uid, scope)
            self.updated()
            return
        if old.auth_type == "oauth":
            await self.manager(scope, uid).clear()
        self._save(scope, uid, lambda: self.registry.remove(uid, scope))

    async def test(self, body):
        if self.probe_lock.locked():
            raise HostingError(409, "MCP_PROBE_BUSY", "正在检测 MCP，请稍后重试")
        async with self.probe_lock:
            scope, uid = body.scope, body.id
            current = self.mcp(scope, uid) if body.use_saved and "id" in body.model_fields_set else None
            saved = self.vaults[scope].read(current) if current else None
            entry, values = merge(body, current, saved)
            manager = (
                self.manager(scope, uid)
                if current and binding(current) == binding(entry) and entry.auth_type == "oauth"
                else None
            )
            result = await probe(entry, values, manager)
            if current == entry and saved == values:
                self.probes[scope, uid] = (entry, result)
            return result

    def catalog(self, data, target):
        if target:
            local = self.library.scan_agent_skills(target)
            states = {i["skill_id"]: i for i in local["items"]}
            items = []
            for row in data["items"]:
                found = states.get(row["skill_id"])
                status = found["status"] if found else "not_installed"
                if found and found["source"] and found["source"] != row["source"]:
                    status = "not_installed"
                items.append({**row, "agent_status": status})
            return {**data, "items": items}
        return data

    async def download(self, source, uid, subdir, overwrite=False, aid=None):
        target = self.target(aid) if aid else None
        if target and not target.primary:
            raise HostingError(409, "AGENT_SKILLS_UNSUPPORTED", "当前 Agent 不支持本机技能安装")
        path, files, partial = await self.hub.download(source, uid, subdir)
        meta = self.library.store(uid, source, path, files, overwrite)
        self.updated()
        result = {"skill": meta, "partial_fallback": partial}
        if target:
            result["installed"] = self.library.install(target, uid, "library")
            self.updated(aid)
        return result
