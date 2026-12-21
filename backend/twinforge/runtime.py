import asyncio

from twinforge.agents import AgentHostManager, AgentRouter
from twinforge.config import Settings, Workspace
from twinforge.connectors import ConnectorRegistry
from twinforge.connectors.dingtalk import DingTalkConnector
from twinforge.connectors.feishu import FeishuConnector
from twinforge.connectors.simulator import Simulator
from twinforge.context import ContextEngine
from twinforge.knowledge import KnowledgeIndex
from twinforge.registry import Registry
from twinforge.silence import SilenceScheduler
from twinforge.storage import Audit, HostingStore


class Runtime:
    def __init__(self, settings: Settings, ws: Workspace):
        self.ws = ws
        self.settings = settings
        self.folder = settings.directory(ws.workspace_id)
        self.clients = set()
        self.audit = Audit(self.folder, settings.salt, self.publish)
        self.graph = ContextEngine(self.folder / "context_index.db", ws.vault_path, ws.predicates)
        self.knowledge = KnowledgeIndex(self.folder / "knowledge.db")
        self.registry = Registry(settings.home, self.folder)
        self.hosting_store = HostingStore(self.folder, ws.workspace_id)
        self.simulator = Simulator(ws.workspace_id)
        self.connectors = ConnectorRegistry()
        self.connectors.register("simulator", self.simulator)
        self.connectors.register("dingtalk", DingTalkConnector(ws.workspace_id, ws.dingtalk))
        self.connectors.register("feishu", FeishuConnector(ws.workspace_id, ws.feishu))
        self.hosting = AgentHostManager(self.hosting_store, self.connectors, self.publish)
        self.router = AgentRouter(self.folder / "runtime", ws.agents, self.hosting)
        self.scheduler = SilenceScheduler(
            ws, self.audit, self.connectors, self.router, self.graph, self.knowledge, self.hosting
        )
        self.index_status = {}

    def publish(self, event):
        for queue in self.clients:
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(event)

    async def start(self):
        self.index_status, _ = await asyncio.gather(
            asyncio.to_thread(self.graph.rebuild_index), self.hosting.startup(self.ws)
        )
        for conn in self.connectors.items.values():
            conn.subscribe(self.scheduler.inbound)

    async def stop(self):
        await self.connectors.shutdown()
        await self.scheduler.shutdown()
        await self.hosting.shutdown()
        await self.router.close()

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
        }

    def agents(self):
        return {
            "items": self.hosting.items(),
            "routing": self.ws.agents,
            "active_agent": self.hosting.active_agent(),
            "twin_id": self.ws.workspace_id,
        }
