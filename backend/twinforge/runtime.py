import asyncio
import sqlite3
from uuid import uuid4

import yaml

from twinforge.agents import AgentHostManager, AgentRequest, AgentRouter
from twinforge.agents.acp import finish
from twinforge.config import EnterpriseContextConfig, LiveKnowledgeSpace, Settings, Workspace
from twinforge.connectors import ConnectorRegistry, EventEnvelope
from twinforge.connectors.cli_manager import CLIConnectorManager, resolve_cli_binary
from twinforge.connectors.dingtalk import DingTalkConnector
from twinforge.connectors.feishu import FeishuConnector
from twinforge.connectors.images import cleanup_workspace
from twinforge.connectors.simulator import Simulator
from twinforge.context import ContextEngine
from twinforge.context.curation import CurationStatus, GraphCurator
from twinforge.context.vault_paths import (
    ensure_vault_skeleton,
    is_sample_graph,
    validate_vault_path,
    writable,
)
from twinforge.context.vault_writer import GraphVaultWriter, load_summary
from twinforge.knowledge import KnowledgeIndex, LiveKnowledgeService, probe_enterprise_context_status
from twinforge.privacy import redact
from twinforge.registry import Registry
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
        self.graph = ContextEngine(self.folder / "context_index.db", ws.vault_path, ws.predicates)
        self.knowledge = KnowledgeIndex(self.folder / "knowledge.db")
        self.live_kb = LiveKnowledgeService(ws)
        self._knowledge_config_lock = asyncio.Lock()
        self.registry = Registry(settings.home, self.folder)
        self.hosting_store = HostingStore(self.folder, ws.workspace_id)
        self.simulator = Simulator(ws.workspace_id)
        self.connectors = ConnectorRegistry()
        self.connectors.register("simulator", self.simulator)
        self.connectors.register(
            "dingtalk", DingTalkConnector(ws.workspace_id, ws.dingtalk, media=ws.media)
        )
        self.connectors.register("feishu", FeishuConnector(ws.workspace_id, ws.feishu, media=ws.media))
        self.hosting = AgentHostManager(
            self.hosting_store, self.connectors, self.publish, on_agent_started=self._on_agent_started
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
        )
        self.index_status = {}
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
        await self.cli_manager.startup()

    async def ingest_event(self, event: EventEnvelope):
        return await self.scheduler.inbound(event)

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
            "default_dws_profile": self.ws.dingtalk.dws_profile,
            "dws_installed": bool(resolve_cli_binary("dws")),
        }

    def _save_spaces(self, spaces):
        updated = Workspace.model_validate({**self.ws.model_dump(), "live_knowledge_spaces": spaces})
        self.settings.save(updated)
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
                space = LiveKnowledgeSpace.model_validate({**data, **changes, "id": space_id})
                spaces[index] = space
                self._save_spaces(spaces)
                return space
            raise HostingError(404, "UNKNOWN_SPACE", "未知知识库空间")

    async def search_live_spaces(self, body):
        if body.space_ids and set(body.space_ids) - {s.id for s in self.ws.live_knowledge_spaces}:
            raise HostingError(422, "UNKNOWN_SPACE", "未知知识库空间")
        return await self.live_kb.search(**body.model_dump())

    async def set_enterprise_context(self, policy: EnterpriseContextConfig):
        async with self._knowledge_config_lock:
            self.settings.save(self.ws.model_copy(update={"enterprise_context": policy}))
            self.ws.enterprise_context = policy
            try:
                await finish(self.hosting.set_enterprise_context(policy))
            finally:
                self.publish(
                    {
                        "type": "enterprise_context_updated",
                        "twin_id": self.ws.workspace_id,
                        "enabled": policy.enabled,
                    }
                )
            return policy

    def enterprise_context_status(self):
        # active_agent() also checks MA credentials, which this probe must never resolve.
        return probe_enterprise_context_status(self.ws, self.hosting_store.running())

    async def recall_knowledge(self, query, zone="owner_self", limit=5):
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
        result = await self.hosting.generate_for_role("recall", request)
        allowed = {item["chunk_id"] for item in items}
        return {
            **result.metadata(request.workspace_id),
            "answer": redact(result.reply_text) if result.action == "reply" else "",
            "citations": [key for key in result.citations if key in allowed],
            "items": items,
        }

    async def curate_graph(self, source_text, focus="entities_and_relations"):
        return await GraphCurator(self.graph, self.hosting).curate(source_text, focus)

    def health(self):
        return {
            "status": "ok",
            "twin_id": self.ws.workspace_id,
            "active_agent": self.hosting.active_agent(),
            "managed_connectors": self.hosting.managed_connectors(),
            "workspace_id": self.ws.workspace_id,
            "display_name": self.ws.display_name,
            "primary": self.ws.agents.primary,
            "pending": len(self.scheduler.pending),
            "counts": self.audit.counts(),
            "graph": self.index_status,
            "vault_path": str(self.ws.vault_path),
            "is_sample_graph": is_sample_graph(self.ws.vault_path),
            "auto_curate_on_agent_start": self.ws.auto_curate_on_agent_start,
            "curation": self.curation_status.model_dump(),
        }

    def agents(self):
        return {
            "items": self.hosting.items(),
            "routing": self.ws.agents,
            "active_agent": self.hosting.active_agent(),
            "twin_id": self.ws.workspace_id,
        }

    def graph_config(self):
        return {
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
                graph = ContextEngine(self.folder / "context_index.db", path, self.ws.predicates)
                index = await asyncio.to_thread(graph.rebuild_index)
                self.ws.vault_path = path
                self.graph = self.scheduler.graph = graph
                self.index_status = index
                self.curation_status = load_summary(path)
            if body.auto_curate_on_agent_start is not None:
                self.ws.auto_curate_on_agent_start = body.auto_curate_on_agent_start
            self.settings.save(self.ws)
            data = self.graph_config()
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
            active = self.hosting.active_agent()
            status = CurationStatus(trigger=trigger, agent_id=agent_id or (active or {}).get("id", ""))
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
            elif not active or active["id"] != status.agent_id:
                if manual:
                    raise HostingError(409, "NO_RUNNING_AGENT", "请先启动已链接的 Agent")
                status.status, status.error = "failed", "Agent 已停止"
            elif not writable(self.ws.vault_path):
                status.status, status.error = "failed", "图谱目录不可写"
            else:
                try:
                    writer = GraphVaultWriter(
                        self.ws.vault_path, self.graph.predicates, self.settings.home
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
                self.audit, self.knowledge, focus=focus
            )
            if result["agent_id"] != status.agent_id:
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
