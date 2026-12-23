import asyncio
import json
import sqlite3
from contextlib import suppress
from uuid import uuid4

import yaml

from twinforge import __version__
from twinforge.agents import AgentHostManager, AgentRequest, AgentRouter
from twinforge.agents.acp import finish
from twinforge.agents.ma_tokens import MATokenStore
from twinforge.config import (
    LEGACY_PROFILE_FIELD,
    ConnectorReplyPolicyUpdate,
    EnterpriseContextConfig,
    GraphContextConfig,
    LiveKnowledgeSpace,
    MessageFilterPolicy,
    ReplyBadgeUpdate,
    Settings,
    Workspace,
    atomic_write,
    digest,
)
from twinforge.connectors import ConnectorRegistry, EventEnvelope
from twinforge.connectors.base import DEFAULT_BADGE, format_reply_text
from twinforge.connectors.cli_manager import CLIConnectorManager, resolve_cli_binary
from twinforge.connectors.dingtalk import DingTalkConnector
from twinforge.connectors.feishu import FeishuConnector
from twinforge.connectors.images import cleanup_workspace
from twinforge.connectors.simulator import Simulator
from twinforge.context import ContextEngine
from twinforge.context.curation import CurationStatus, GraphCurator
from twinforge.context.external_sources import SOURCE_LABELS, load_sources
from twinforge.context.vault_paths import (
    ensure_vault_skeleton,
    is_sample_graph,
    validate_readonly_file_path,
    validate_vault_path,
    writable,
)
from twinforge.context.vault_writer import GraphVaultWriter, load_summary
from twinforge.knowledge import ECContextService, ECOAuthManager, KnowledgeIndex, LiveKnowledgeService
from twinforge.knowledge.ec_import import ECImport, parse_import
from twinforge.knowledge.ec_probe import probe_connector
from twinforge.knowledge.ec_secrets import (
    ECSecrets,
    ECSecretStore,
    ECTestInput,
    EnterpriseContextUpdate,
    merge_config,
)
from twinforge.knowledge.enterprise_context import public_enterprise_context_status
from twinforge.privacy import redact
from twinforge.registry import Registry
from twinforge.registry.extensions import Extensions
from twinforge.silence import SilenceScheduler
from twinforge.storage import Audit, HostingError, HostingStore, now_ms


class Runtime:
    def __init__(self, settings: Settings, ws: Workspace):
        self.ws = ws
        self.settings = settings
        self.folder = settings.directory(ws.workspace_id)
        self.clients = set()
        self.audit = Audit(self.folder, settings.salt, self.publish)
        ws.vault_path = validate_vault_path(
            ws.vault_path, settings_home=settings.home, allow_sample=True, must_exist=True
        )
        self.graph = self._context_engine(ws.vault_path)
        self.knowledge = KnowledgeIndex(self.folder / "knowledge.db", plugins=lambda: ws.reply_plugins)
        self.live_kb = LiveKnowledgeService(ws)
        self._knowledge_config_lock = asyncio.Lock()
        self.ec_secrets = ECSecretStore(self.folder)
        self.ec_oauth = ECOAuthManager(
            self.folder,
            on_update=self._oauth_updated,
            current_policy=lambda: self.ws.enterprise_context,
        )
        self.ec_service = ECContextService(ws, self.ec_secrets, self.ec_oauth)
        self._ec_probe_lock = asyncio.Lock()
        self._ec_cache = self.folder / "ec_tools_cache.json"
        self._ec_last_probe = self._load_ec_cache()
        # Invalidate stale credentials and catalogs after offline workspace edits, too.
        oauth_state = self.ec_oauth.public_status(ws.enterprise_context)
        if ws.enterprise_context.auth_type == "oauth" and not oauth_state["has_token"]:
            self._clear_ec_cache()
        self._policy_config_lock = asyncio.Lock()
        self.registry = Registry(settings.home, self.folder)
        self.extensions = Extensions(self)
        self.hosting_store = HostingStore(self.folder, ws.workspace_id)
        ding = DingTalkConnector(ws.workspace_id, ws.dingtalk, media=ws.media)
        self.simulator = Simulator(ws.workspace_id, material_search=ding.search_material_metadata)
        self.connectors = ConnectorRegistry()
        self.connectors.register("simulator", self.simulator)
        self.connectors.register("dingtalk", ding)
        self.connectors.register("feishu", FeishuConnector(ws.workspace_id, ws.feishu, media=ws.media))
        self.hosting = AgentHostManager(
            self.hosting_store,
            self.connectors,
            self.publish,
            on_agent_started=self._on_agent_started,
            ma_tokens=MATokenStore(settings.home, self.folder),
        )
        self._graph_config_lock = asyncio.Lock()
        self._curation_lock = asyncio.Lock()
        self._curation_task = None
        self._trigger_tasks = set()
        self._stopping = False
        self.curation_status = load_summary(ws.vault_path)
        self.router = AgentRouter(self.folder / "runtime", ws.agents, self.hosting)
        self.scheduler = SilenceScheduler(
            ws,
            self.audit,
            self.connectors,
            self.router,
            self.graph,
            self.knowledge,
            self.hosting,
            self.live_kb,
            self.ec_service,
        )
        self.index_status = {}
        for connector in self.connectors.items.values():
            connector.bind_self_reply_checker(self.scheduler.is_self_reply)
        self.cli_manager = CLIConnectorManager(self)

    def publish(self, event):
        for queue in self.clients:
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(event)

    def _cleanup_media(self):
        workdirs = {
            row["workdir"]
            for row in self.hosting_store.configs().values()
            if row["linked_at"] is not None and row["protocol"] == "cli" and row["workdir"]
        }
        cleanup_workspace(self.folder, workdirs)

    async def start(self, *, new_workspace=False):
        self._stopping = False
        self._cleanup_media()
        self.index_status = await asyncio.to_thread(self.graph.rebuild_index)
        # Registering a workspace is read-only for its existing vault. The implicit
        # demo bootstrap during registration must not seed it with synthetic pages.
        if new_workspace:
            self.hosting.on_agent_started = None
        try:
            await self.hosting.startup(self.ws)
        finally:
            self.hosting.on_agent_started = self._on_agent_started
        for conn in self.connectors.items.values():
            conn.subscribe(self.ingest_event)
        self.scheduler.restore_pauses()
        await self.cli_manager.startup()

    async def ingest_event(self, event: EventEnvelope):
        return await self.scheduler.inbound(event)

    def clear_simulator_history(self, conversation_id):
        key = ("simulator", conversation_id)
        if key in self.scheduler.sending:
            raise HostingError(409, "IN_FLIGHT", "正在投递，请稍后清空会话")
        self.scheduler.cancel_conversation(key, "SIMULATOR_CLEARED")
        self.scheduler.conv_buffer.clear_conversation(*key)
        return self.simulator.clear_history(conversation_id)

    @staticmethod
    def _public_rule(policy):
        return {
            **policy.model_dump(exclude={"legacy_reply_badges"}),
            "default_badge_text": DEFAULT_BADGE,
            "default_message_filter": MessageFilterPolicy().model_dump(),
            "preview": format_reply_text(
                "收到，我看完同步你。",
                enabled=policy.reply_badge_enabled,
                badge_text=policy.reply_badge_text,
            ),
        }

    def connector_rule(self, cid):
        policy = self.scheduler.connector_policy(cid)
        capabilities = self.connectors.get(cid).capabilities()
        return {
            "twin_id": self.ws.workspace_id,
            "connector_id": cid,
            "reply_policy": self._public_rule(policy),
            "capabilities": capabilities,
            "takeover_runtime": capabilities.takeover_runtime(policy.takeover_detection_mode),
            "active_pauses_count": self.hosting_store.pause_summary(cid)[0],
        }

    def reply_badge_config(self):
        policy = self.ws.orchestration
        badge = self._public_rule(policy)
        return {
            "twin_id": self.ws.workspace_id,
            **{
                key: badge[key]
                for key in ("reply_badge_enabled", "reply_badge_text", "default_badge_text", "preview")
            },
            "deprecated": True,
            "per_connector": {
                cid: self._public_rule(self.scheduler.connector_policy(cid))
                for cid in self.connectors.items
            },
        }

    @staticmethod
    def _updated_policy(prev, changes):
        if "message_filter" in changes:
            changes = {
                **changes,
                "message_filter": {**prev.message_filter.model_dump(), **changes["message_filter"]},
            }
        legacy = prev.legacy_reply_badges.copy()
        if (
            prev.reply_badge_text
            and changes.get("reply_badge_text", prev.reply_badge_text) != prev.reply_badge_text
        ):
            legacy.append(prev.reply_badge_text)
        return type(prev).model_validate(
            {**prev.model_dump(), **changes, "legacy_reply_badges": legacy}
        )

    def save_workspace(self, *, plugin_update=None, **changes):
        # Trust is edited only in YAML. Keep pending edits on disk without granting
        # a running connector new access before the workspace is restarted.
        try:
            stored = self.settings.load(self.ws.workspace_id)
        except (ValueError, yaml.YAMLError):
            raise ValueError("工作区配置无效，请检查 workspace.yaml") from None
        if plugin_update:
            # Apply just the submitted delta, preserving offline edits to other settings.
            stored.reply_plugins = plugin_update(stored.reply_plugins)
            self.settings.save(stored)
            return
        for cid in ("dingtalk", "feishu"):
            config = changes.get(cid, getattr(self.ws, cid))
            internal = getattr(stored, cid).internal
            if config.internal != internal:
                changes[cid] = config.model_copy(update={"internal": internal})
        changes.setdefault("reply_plugins", stored.reply_plugins)
        self.settings.save(self.ws.model_copy(update=changes))

    async def update_reply_plugin(self, plugin_id, changes):
        from twinforge.reply_plugins.registry import BUILTINS

        if plugin_id not in BUILTINS:
            raise ValueError("未知回复插件")

        def merge(current, patch):
            return {
                **current,
                **{
                    key: merge(current[key], value)
                    if isinstance(current.get(key), dict) and isinstance(value, dict)
                    else value
                    for key, value in patch.items()
                },
            }

        def updated(config):
            old = getattr(config, plugin_id)
            new = type(old).model_validate(merge(old.model_dump(), changes))
            return config.model_copy(update={plugin_id: new})

        async with self._policy_config_lock:
            # Merge the same delta independently. Unrelated pending YAML edits
            # remain on disk and never elevate the running connector or plugin.
            active = updated(self.ws.reply_plugins)
            self.save_workspace(plugin_update=updated)
            self.ws.reply_plugins = active
            self.scheduler.reload_plugins()
            self.publish(
                {
                    "type": "reply_plugin_updated",
                    "plugin_id": plugin_id,
                    "twin_id": self.ws.workspace_id,
                }
            )
            return getattr(active, plugin_id)

    def _save_policies(self, ids, changes, *, broadcast=False):
        updates = {}
        for cid in ids:
            previous = self.scheduler.connector_policy(cid)
            policy = self._updated_policy(previous, changes)
            updates[cid] = getattr(self.ws, cid).model_copy(update={"reply_policy": policy})
        if broadcast:
            updates["orchestration"] = self._updated_policy(self.ws.orchestration, changes)
        # Save all channels in one atomic workspace replacement before publishing live changes.
        self.save_workspace(**updates)
        if broadcast:
            self.ws.orchestration = self.scheduler.policy = updates["orchestration"]
            self.publish({"type": "reply_badge_updated", "twin_id": self.ws.workspace_id, **changes})
        for cid in ids:
            config = getattr(self.ws, cid)
            old = config.reply_policy
            config.reply_policy = new = updates[cid].reply_policy
            changed = 0
            if not new.pause_on_owner_takeover:
                changed = self.hosting_store.clear_takeover_pauses(cid)
            elif new.takeover_pause_seconds < old.takeover_pause_seconds:
                changed = self.hosting_store.clamp_takeover_pauses(cid, new.takeover_pause_seconds)
            if changed:
                self.scheduler.publish_pause(cid)
            self.publish(
                {
                    "type": "connector_policy_updated",
                    "twin_id": self.ws.workspace_id,
                    "connector_id": cid,
                    "reply_policy": self._public_rule(new),
                }
            )

    async def update_connector_policy(self, cid, body: ConnectorReplyPolicyUpdate):
        async with self._policy_config_lock:
            self._save_policies([cid], body.model_dump(exclude_unset=True))
            return self.connector_rule(cid)

    async def update_reply_badge(self, body: ReplyBadgeUpdate):
        async with self._policy_config_lock:
            self._save_policies(self.connectors.items, body.model_dump(), broadcast=True)
            return self.reply_badge_config()

    async def stop(self):
        self._stopping = True
        await self.cli_manager.shutdown()
        tasks = [*self._trigger_tasks]
        if self._curation_task:
            tasks.append(self._curation_task)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.connectors.shutdown()
        await self.scheduler.shutdown()
        await self.hosting.shutdown()
        await self.router.close()
        self._cleanup_media()

    def live_spaces(self):
        return {
            "twin_id": self.ws.workspace_id,
            "items": self.ws.live_knowledge_spaces,
            "default_cli_profile": self.ws.dingtalk.cli_profile,
            "dws_installed": bool(resolve_cli_binary("dws")),
        }

    def _save_spaces(self, spaces):
        updated = Workspace.model_validate({**self.ws.model_dump(), "live_knowledge_spaces": spaces})
        self.save_workspace(live_knowledge_spaces=updated.live_knowledge_spaces)
        self.ws.live_knowledge_spaces = updated.live_knowledge_spaces
        self.publish(
            {"type": "live_spaces_updated", "twin_id": self.ws.workspace_id, "count": len(spaces)}
        )

    async def add_live_space(self, space: LiveKnowledgeSpace):
        async with self._knowledge_config_lock:
            if any(s.id == space.id for s in self.ws.live_knowledge_spaces):
                raise HostingError(409, "SPACE_EXISTS", "知识库空间 ID 已存在")
            self._save_spaces([*self.ws.live_knowledge_spaces, space])
            return space

    async def update_live_space(self, space_id, changes, *, replace=False):
        async with self._knowledge_config_lock:
            spaces = self.ws.live_knowledge_spaces.copy()
            for index, current in enumerate(spaces):
                if current.id != space_id:
                    continue
                if changes is None:
                    spaces.pop(index)
                    self._save_spaces(spaces)
                    return {"ok": True, "id": space_id}
                if changes.get("id", space_id) != space_id:
                    raise HostingError(422, "SPACE_ID_MISMATCH", "空间 ID 不可修改")
                data = {} if replace else current.model_dump()
                if LEGACY_PROFILE_FIELD in changes:
                    data.pop("cli_profile", None)
                space = LiveKnowledgeSpace.model_validate({**data, **changes, "id": space_id})
                spaces[index] = space
                self._save_spaces(spaces)
                return space
            raise HostingError(404, "UNKNOWN_SPACE", "未知知识库空间")

    async def search_live_spaces(self, body):
        if body.space_ids and set(body.space_ids) - {s.id for s in self.ws.live_knowledge_spaces}:
            raise HostingError(422, "UNKNOWN_SPACE", "未知知识库空间")
        return await self.live_kb.search(**body.model_dump())

    def _load_ec_cache(self):
        path = self._ec_cache
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024 * 1024:
                return None
            data = json.loads(path.read_bytes())
            if data["policy"] == digest(self.ws.enterprise_context.model_dump_json()):
                probe = data["probe"]
                if probe["ok"] is True and isinstance(probe["tools"], list):
                    return {**probe, "tools_source": "cache"}
        except (ValueError, KeyError, TypeError, OSError, RecursionError):
            pass
        return None

    def _clear_ec_cache(self):
        self._ec_last_probe = None
        with suppress(OSError):
            self._ec_cache.unlink(missing_ok=True)

    def _oauth_updated(self, state):
        if state == "expired":
            self._clear_ec_cache()
        self.publish({"type": "ec_oauth_updated", "twin_id": self.ws.workspace_id, "state": state})

    async def start_ec_oauth(self, origin):
        async with self._knowledge_config_lock:
            return await self.ec_oauth.start_auth(self.ws.enterprise_context, origin)

    async def complete_ec_oauth_callback(self, state, code, error):
        async with self._knowledge_config_lock:
            result = await self.ec_oauth.complete_callback(
                self.ws.enterprise_context, state, code, error
            )
            if result[0]:
                self._clear_ec_cache()
            return result

    async def disconnect_ec_oauth(self):
        async with self._knowledge_config_lock:
            await self.ec_oauth.clear()
            self._clear_ec_cache()
            self._oauth_updated("unauthorized")
            await finish(
                self.hosting.set_enterprise_context(self.ws.enterprise_context, force_refresh=True)
            )
            return {
                "ok": True,
                "twin_id": self.ws.workspace_id,
                "ec_status": self.enterprise_context_status(),
            }

    async def set_enterprise_context(
        self, body: EnterpriseContextConfig | EnterpriseContextUpdate | ECImport
    ):
        async with self._knowledge_config_lock:
            current = self.ws.enterprise_context
            if isinstance(body, ECImport):
                body = parse_import(body, current, save=True)
            if isinstance(body, EnterpriseContextConfig):
                body = EnterpriseContextUpdate.model_validate(body.model_dump())
            previous = self.ec_secrets.read()
            policy, secrets = merge_config(current, body, previous)
            changed = previous != secrets
            if changed:
                self.ec_secrets.write(secrets)
            try:
                self.save_workspace(enterprise_context=policy)
            except (OSError, ValueError, yaml.YAMLError):
                if changed:
                    self.ec_secrets.write(previous)
                raise HostingError(500, "EC_STORAGE_ERROR", "工作区保存失败，已保留原配置") from None
            if changed or policy != current:
                self._clear_ec_cache()
            self.ws.enterprise_context = policy
            reset = policy.server_url != current.server_url or policy.auth_type != "oauth"
            try:
                if reset:
                    await finish(self.ec_oauth.clear())
                await finish(self.hosting.set_enterprise_context(policy, force_refresh=changed))
            finally:
                self.publish(
                    {
                        "type": "enterprise_context_updated",
                        "twin_id": self.ws.workspace_id,
                        "enabled": policy.enabled,
                    }
                )
                if reset:
                    self._oauth_updated("unauthorized" if policy.server_url else "not_configured")
            return policy

    def enterprise_context_status(self):
        # active_agent() also checks MA credentials, which this probe must never resolve.
        return public_enterprise_context_status(
            self.ws,
            self.hosting_store.running_agents(),
            oauth=self.ec_oauth,
            last_probe=self._ec_last_probe,
        )

    async def test_enterprise_context(self, body: ECTestInput):
        if self._ec_probe_lock.locked():
            raise HostingError(409, "EC_PROBE_BUSY", "已有检测正在进行")
        async with self._ec_probe_lock:
            current = self.ws.enterprise_context
            previous = self.ec_secrets.read() if body.use_saved else ECSecrets()
            base = current if body.use_saved else EnterpriseContextConfig()
            policy, secrets = merge_config(base, body, previous)
            snapshot = self.ws.model_copy(update={"enterprise_context": policy})
            agent = self.hosting_store.running_agents()
            oauth = (
                self.ec_oauth
                if body.use_saved
                and policy.server_url == current.server_url
                and policy.auth_type == current.auth_type
                else None
            )
            generation = self.ec_oauth.generation
            result = await probe_connector(policy, secrets, oauth)
            # A draft cannot become the saved connector's status, even if another tab saves mid-probe.
            if (
                body.use_saved
                and not body.model_fields_set - {"use_saved"}
                and self.ws.enterprise_context is current
                and generation == self.ec_oauth.generation
            ):
                self._ec_last_probe = result
                with suppress(OSError):
                    if result["ok"]:
                        data = {"policy": digest(policy.model_dump_json()), "probe": result}
                        atomic_write(self._ec_cache, json.dumps(data, ensure_ascii=False))
                    else:
                        self._ec_cache.unlink(missing_ok=True)
            status = public_enterprise_context_status(snapshot, agent, oauth=oauth, last_probe=result)
            return {**result, "ec_status": status}

    async def recall_knowledge(self, query, zone="owner_self", limit=5, agent_id=None):
        query = redact(query)[:4000]
        hits = self.knowledge.search(query, zone, min(limit, 20))
        items = [
            {key: redact(hit[key]) for key in ("chunk_id", "title", "snippet", "source_name")}
            for hit in hits
        ]
        request = AgentRequest(
            workspace_id=self.ws.workspace_id,
            trace_id=uuid4().hex,
            session=f"knowledge_qa/{zone}",
            role="knowledge_qa",
            model_role="recall",
            system_instructions="仅依据提供的知识片段按相关性重排并回答，citations 填入所引用的片段 ID。无依据时说明不足。",
            user_payload=query,
            context_blocks=[
                {"id": item["chunk_id"], "layer": "knowledge", "text": item["snippet"]}
                for item in items
            ],
        )
        result = await self.hosting.generate_for_role("recall", request, agent_id=agent_id)
        allowed = {item["chunk_id"] for item in items}
        return {
            **result.metadata(request.workspace_id),
            "answer": redact(result.reply_text) if result.action == "reply" else "",
            "citations": [key for key in result.citations if key in allowed],
            "items": items,
        }

    async def curate_graph(self, source_text, focus="entities_and_relations", agent_id=None):
        return await GraphCurator(self.graph, self.hosting).curate(
            source_text, focus, agent_id=agent_id
        )

    def running_state(self):
        agents = self.hosting.running_agents()
        return {
            "active_agent": next(iter(agents), None),
            "running_agents": agents,
            "running_count": len(agents),
        }

    def health(self):
        return {
            "version": __version__,
            "status": "ok",
            "twin_id": self.ws.workspace_id,
            **self.running_state(),
            "managed_connectors": self.hosting.managed_connectors(),
            "workspace_id": self.ws.workspace_id,
            "display_name": self.ws.display_name,
            "primary": self.ws.agents.primary,
            "pending": len(self.scheduler.pending),
            "counts": self.audit.counts(),
            "graph": self.index_status,
            "graph_mode": self.ws.graph_context.mode,
            "vault_path": str(self.ws.vault_path),
            "is_sample_graph": is_sample_graph(self.ws.vault_path),
            "auto_curate_on_agent_start": self.ws.auto_curate_on_agent_start,
            "curation": self.curation_status.model_dump(),
        }

    def agents(self):
        return {
            "items": self.hosting.items(),
            "routing": self.ws.agents,
            **self.running_state(),
            "twin_id": self.ws.workspace_id,
        }

    def _context_engine(self, path):
        return ContextEngine(
            self.folder / "context_index.db",
            path,
            self.ws.predicates,
            config=self.ws.graph_context,
            settings_home=self.settings.home,
        )

    def workbench(self):
        return self.graph.workbench(self.audit)

    def graph_config(self):
        context = self.ws.graph_context
        sources = load_sources(context, self.settings.home)
        return {
            "graph_context": context.model_dump(mode="json"),
            "graph_mode": context.mode,
            "external_sources_status": {f"readonly_{k}_file": s.info() for k, s in sources.items()},
            "twin_id": self.ws.workspace_id,
            "vault_path": str(self.ws.vault_path),
            "auto_curate_on_agent_start": self.ws.auto_curate_on_agent_start,
            "is_sample_graph": is_sample_graph(self.ws.vault_path),
            "writable": writable(self.ws.vault_path),
            "index_status": self.index_status,
            "curation": self.curation_status.model_dump(),
        }

    async def rebuild_graph(self):
        async with self._graph_config_lock:
            self.index_status = await asyncio.to_thread(self.graph.rebuild_index)
            return self.index_status

    async def update_graph_config(self, body):
        async with self._graph_config_lock:
            changes = body.model_dump(include=set(GraphContextConfig.model_fields), exclude_none=True)
            for kind in SOURCE_LABELS:
                key = f"readonly_{kind}_file"
                if key in changes:
                    if self._curation_lock.locked():
                        raise HostingError(409, "CURATION_IN_PROGRESS", "图谱梳理期间不能更换只读文件")
                    changes[key] = (
                        validate_readonly_file_path(changes[key], settings_home=self.settings.home)
                        if changes[key]
                        else None
                    )
            context = GraphContextConfig.model_validate(
                {**self.ws.graph_context.model_dump(), **changes}
            )
            path = self.ws.vault_path
            if body.vault_path is not None:
                if self._curation_lock.locked():
                    raise HostingError(409, "CURATION_IN_PROGRESS", "当前已有图谱梳理任务正在运行")
                path = validate_vault_path(
                    body.vault_path,
                    settings_home=self.settings.home,
                    allow_sample=True,
                    must_exist=not body.create_if_missing,
                )
                if not path.exists():
                    ensure_vault_skeleton(
                        path, init_skeleton=body.init_skeleton, settings_home=self.settings.home
                    )
            if path != self.ws.vault_path:
                graph = self._context_engine(path)
                index = await asyncio.to_thread(graph.rebuild_index)
                self.ws.vault_path = path
                self.graph = self.scheduler.graph = graph
                self.index_status = index
                self.curation_status = load_summary(path)
            if body.auto_curate_on_agent_start is not None:
                self.ws.auto_curate_on_agent_start = body.auto_curate_on_agent_start
            self.save_workspace(graph_context=context)
            self.ws.graph_context = self.graph.config = context
            data = await asyncio.to_thread(self.graph_config)
            self.publish({"type": "graph_config_updated", **data})
            return data

    def _on_agent_started(self, agent_id):
        if self._stopping:
            return
        task = asyncio.create_task(self.trigger_auto_curation("agent_start", agent_id=agent_id))
        self._trigger_tasks.add(task)
        task.add_done_callback(self._trigger_tasks.discard)

    def _publish_curation(self):
        self.publish(
            {
                "type": "graph_curation_updated",
                "twin_id": self.ws.workspace_id,
                "curation": self.curation_status.model_dump(),
                "index_status": self.index_status,
            }
        )

    async def trigger_auto_curation(
        self, trigger, *, focus="entities_and_relations", wait=False, agent_id=None
    ):
        manual = trigger == "manual"
        async with self._graph_config_lock:
            if self._curation_lock.locked():
                if manual:
                    raise HostingError(409, "CURATION_IN_PROGRESS", "当前已有图谱梳理任务正在运行")
                return {"started": False, "status": "running"}
            target = self.hosting.role_agent("graph") if agent_id is None else agent_id
            status = CurationStatus(trigger=trigger, agent_id=target or "")
            if not manual and not self.ws.auto_curate_on_agent_start:
                status.status = "skipped_disabled"
            elif is_sample_graph(self.ws.vault_path):
                status.summary = "内置示例图谱为只读目录，请先切换到自定义本地目录"
                if manual:
                    raise HostingError(409, "VAULT_READONLY_SAMPLE", status.summary)
                # A repeated no-op on the same read-only vault has no new graph state.
                if self.curation_status.status == "skipped_readonly":
                    return {"started": False, "status": "skipped_readonly"}
                status.status = "skipped_readonly"
            elif not self.hosting.is_running(status.agent_id):
                if manual:
                    raise HostingError(409, "NO_RUNNING_AGENT", "请先启动已链接的 Agent")
                status.status, status.error = "failed", "Agent 已停止"
            elif not writable(self.ws.vault_path):
                status.status, status.error = "failed", "图谱目录不可写"
            else:
                try:
                    writer = GraphVaultWriter(
                        self.ws.vault_path,
                        self.graph.predicates,
                        self.settings.home,
                        readonly_files=[
                            getattr(self.ws.graph_context, f"readonly_{kind}_file")
                            for kind in SOURCE_LABELS
                        ],
                    )
                except (HostingError, OSError, ValueError):
                    status.status, status.error = "failed", "图谱目录不可写"
            self.curation_status = status
            if status.status != "idle":
                status.finished_at_ms = now_ms()
                self._publish_curation()
                if manual:
                    raise HostingError(400, "VAULT_NOT_WRITABLE", status.error)
                return {"started": False, "status": status.status}
            await self._curation_lock.acquire()
            status.status, status.run_id, status.started_at_ms = "running", uuid4().hex, now_ms()
            self._publish_curation()
            task = self._curation_task = asyncio.create_task(self._curate(writer, status, focus))
            task.add_done_callback(lambda _: self._curation_lock.release())
        if wait:
            error = await asyncio.shield(task)
            if error:
                raise error
        return {"started": True, "status": self.curation_status.status}

    async def _curate(self, writer, status, focus):
        async def commit(result):
            completed = await asyncio.to_thread(writer.write, self.graph, result, status)
            await self.rebuild_graph()
            self.curation_status = completed

        writing = False
        try:
            result = await GraphCurator(self.graph, self.hosting).curate_workspace(
                self.audit, self.knowledge, focus=focus, agent_id=status.agent_id
            )
            if result["agent_id"] != status.agent_id or not self.hosting.is_running(status.agent_id):
                raise RuntimeError("梳理期间 Agent 已切换")
            writing = True
            await finish(commit(result))
        except asyncio.CancelledError:
            if self.curation_status.status == "running":
                status.status, status.error = "failed", "服务正在停止，梳理已取消"
            raise
        except (
            HostingError,
            OSError,
            ValueError,
            RuntimeError,
            KeyError,
            AttributeError,
            TypeError,
            sqlite3.Error,
            yaml.YAMLError,
        ):
            # Model responses and filesystem exceptions may contain private data.
            self.curation_status = status
            status.status = "failed"
            if writing:
                status.error = "无法安全写入图谱或更新索引，请检查目标文件与目录权限"
                return HostingError(400, "VAULT_NOT_WRITABLE", status.error)
            status.error = "Agent 生成失败，请检查运行状态与图谱模型配置"
            return HostingError(502, "AGENT_GENERATION_FAILED", status.error)
        finally:
            if status.status == "failed":
                status.finished_at_ms = now_ms()
                status.duration_ms = status.finished_at_ms - status.started_at_ms
            self._publish_curation()
