import asyncio
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import Field, ValidationError, model_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware

from twinforge.config import (
    AgentLinkInput,
    AgentModelsUpdateInput,
    AgentName,
    Config,
    Routing,
    Settings,
    Slug,
    Workspace,
)
from twinforge.connectors import TrustZone
from twinforge.context.curation import MAX_SOURCE
from twinforge.knowledge import ONLINE, KnowledgeSource
from twinforge.knowledge import Scope as Disclosure
from twinforge.registry import Entry, ProjectionCompiler, Scope
from twinforge.runtime import Runtime
from twinforge.storage import HostingError, now_ms


class WorkspaceInput(Config):
    workspace_id: Slug
    display_name: str = Field(min_length=1, max_length=64)
    vault_path: Path | None = None


class Simulation(Config):
    conversation_id: str = Field("demo-dm", min_length=1, max_length=128)
    conversation_type: Literal["dm", "group"] = "dm"
    sender_id: str = Field("guest", min_length=1, max_length=128)
    event_id: str | None = Field(None, min_length=1, max_length=128)
    message_id: str | None = Field(None, min_length=1, max_length=128)
    text: str = Field("", max_length=4000)
    mention: bool = True
    is_read: bool = False
    silence_sec: float | None = Field(None, ge=2, le=10)


class StartRequest(Config):
    switch: bool = False


class RecallInput(Config):
    query: str = Field(min_length=1, max_length=4000, pattern=r"\S")
    zone: TrustZone = TrustZone.OWNER_SELF
    limit: int = Field(5, ge=1, le=20)


class CurationInput(Config):
    source_text: str = Field(min_length=1, max_length=MAX_SOURCE, pattern=r"\S")
    focus: str = Field("entities_and_relations", max_length=100)


class BindingInput(Config):
    agent_id: str
    reassign: bool = False


class ConnectorBatch(Config):
    connector_id: str | None = None
    connector_ids: list[str] | None = None
    reassign: bool = False

    @model_validator(mode="after")
    def one_selection(self):
        if (self.connector_id is None) == (self.connector_ids is None) or self.connector_ids == []:
            raise ValueError("请选择一个或多个连接器")
        return self


class Toggle(Config):
    enabled: bool


class Rating(Config):
    outbound_id: int
    rating: Literal["thumbs_up", "needs_improvement", "edited"]


def same_host(request):
    origin = request.headers.get("origin")
    return not origin or origin in (
        "http://" + request.headers["host"],
        "https://" + request.headers["host"],
    )


def create_app(home: Path | None = None):
    settings = Settings(home)
    runtimes = {}

    @asynccontextmanager
    async def lifespan(app):
        try:
            for name in settings.ids():
                runtime = Runtime(settings, settings.load(name))
                runtimes[name] = runtime
                await runtime.start()
            yield
        finally:
            await asyncio.gather(*(r.stop() for r in runtimes.values()))

    app = FastAPI(title="TwinForge", version="0.1.0", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.runtimes = runtimes
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver", "[::1]"]
    )

    @app.middleware("http")
    async def protect(request: Request, call_next):
        if not same_host(request):
            return JSONResponse({"detail": "仅允许同源访问"}, 403)
        if (
            request.method in ("POST", "PUT", "PATCH")
            and request.headers.get("content-type", "").split(";")[0] != "application/json"
            and await request.body()
        ):
            return JSONResponse({"detail": "需要 JSON 请求"}, 415)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    @app.exception_handler(ValidationError)
    async def validation(request, exc):
        return JSONResponse({"detail": "参数格式不正确，请检查输入及凭据引用"}, 422)

    @app.exception_handler(HostingError)
    async def hosting_error(request, exc):
        return JSONResponse(exc.payload, exc.status_code)

    @app.exception_handler(ValueError)
    async def invalid(request, exc):
        return JSONResponse({"detail": str(exc)[:100]}, 400)

    @app.exception_handler(sqlite3.IntegrityError)
    async def conflict(request, exc):
        return JSONResponse({"detail": "该记录已经存在"}, 409)

    def select(workspace: str | None = None):
        runtime = runtimes.get(workspace or settings.config.default_workspace)
        if not runtime:
            raise HostingError(404, "UNKNOWN_WORKSPACE", "未知工作区", resource_id=workspace)
        return runtime

    Local = Annotated[Runtime, Depends(select)]

    @app.get("/api/workspaces")
    async def workspaces():
        return {
            "default": settings.config.default_workspace,
            "items": [{"id": name, "name": r.ws.display_name} for name, r in runtimes.items()],
        }

    @app.post("/api/workspaces", status_code=201)
    async def new_workspace(data: WorkspaceInput):
        if data.workspace_id in settings.ids():
            raise HTTPException(409, "工作区已存在")
        ws = Workspace(**data.model_dump(exclude_none=True))
        if not ws.vault_path.is_dir():
            raise ValueError("图谱目录不存在")
        settings.save(ws)
        runtime = Runtime(settings, ws)
        await runtime.start()
        runtimes[ws.workspace_id] = runtime
        return runtime.health()

    @app.get("/api/health")
    async def health(r: Local):
        return r.health()

    @app.get("/api/audit")
    async def audit(r: Local, limit: int = Query(100, ge=1, le=500)):
        return r.audit.recent(limit)

    @app.get("/api/events")
    async def events(r: Local, limit: int = Query(100, ge=1, le=500)):
        return r.audit.recent(limit)["events"]

    @app.post("/api/feedback")
    async def feedback(r: Local, body: Rating):
        return r.audit.rate(body.outbound_id, body.rating)

    @app.websocket("/ws/events")
    async def stream(ws: WebSocket, workspace: str | None = None):
        runtime = runtimes.get(workspace or settings.config.default_workspace)
        if not runtime or not same_host(ws):
            await ws.close(code=1008)
            return
        await ws.accept()
        queue = asyncio.Queue(maxsize=128)
        runtime.clients.add(queue)

        async def send():
            await ws.send_json({"type": "connected", "workspace": runtime.ws.workspace_id})
            while True:
                await ws.send_json(await queue.get())

        task = asyncio.create_task(send())
        try:
            while True:
                await ws.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            runtime.clients.discard(queue)

    @app.get("/api/connectors")
    async def connectors(r: Local):
        return r.connectors.describe(r.hosting.managed_connectors(), r.ws.simulator_window_sec)

    @app.get("/api/connectors/{connector_id}/binding")
    async def binding(connector_id: str, r: Local):
        return r.hosting.resolve_route(connector_id)

    @app.put("/api/connectors/{connector_id}/binding")
    async def bind(connector_id: str, body: BindingInput, r: Local):
        old = await r.hosting.update_bindings([connector_id], body.agent_id, reassign=body.reassign)
        return {
            "ok": True,
            "twin_id": r.ws.workspace_id,
            "changed": old[connector_id] != body.agent_id,
            "previous_agent_id": old[connector_id],
            "binding": r.hosting.resolve_route(connector_id),
        }

    @app.delete("/api/connectors/{connector_id}/binding")
    async def unbind(connector_id: str, r: Local):
        old = await r.hosting.update_bindings([connector_id], remove=True)
        return {
            "ok": True,
            "twin_id": r.ws.workspace_id,
            "connector_id": connector_id,
            "previous_agent_id": old[connector_id],
        }

    @app.post("/api/webhooks/{platform}")
    async def webhook(platform: Literal["dingtalk", "feishu"], request: Request, r: Local):
        conn = r.connectors.get(platform)
        if not conn.config.enabled or conn.config.mode != "webhook":
            raise HTTPException(403, "连接器未启用")
        body = await request.body()
        if len(body) > 1024 * 1024:
            raise HTTPException(413)
        try:
            if platform == "dingtalk":
                if not conn.verify_signature(
                    request.headers.get("timestamp", ""), request.headers.get("sign", "")
                ):
                    raise PermissionError
                event = conn.parse(await request.json())
            else:
                event = conn.webhook(request.headers, body)
        except PermissionError:
            raise HTTPException(403, "验签失败") from None
        except (ValueError, TypeError, KeyError, AttributeError):
            raise HTTPException(400, "无效的平台事件") from None
        if isinstance(event, dict):
            return event
        if event:
            await r.scheduler.inbound(event)
        return {"code": 0}

    @app.post("/api/simulator/{action}")
    async def simulate(
        action: Literal["inbound", "reply", "read", "recall"], body: Simulation, r: Local
    ):
        if action == "inbound" and not body.text.strip():
            raise ValueError("请输入消息")
        e = r.simulator.make(**body.model_dump(exclude={"silence_sec"}), action=action)
        return await r.scheduler.inbound(e, body.silence_sec)

    @app.get("/api/simulator/history")
    async def history(r: Local, conversation_id: str = "demo-dm"):
        return {
            "items": [
                item for item in r.simulator.history if item["conversation_id"] == conversation_id
            ],
            "pending": r.scheduler.state(conversation_id),
            "now_ms": now_ms(),
        }

    @app.get("/api/agents")
    async def agents(r: Local):
        return r.agents()

    @app.post("/api/agents/probe")
    async def probe(r: Local):
        await r.hosting.refresh()
        return r.agents()

    @app.put("/api/agents")
    async def configure(r: Local, body: Routing):
        if body.primary == body.fallback:
            raise ValueError("主备底座不能相同")
        if r.scheduler.pending or r.scheduler.sending:
            raise HTTPException(409, "请待当前会话处理完毕后切换")
        await r.hosting.sync_profiles(body.profiles)
        r.ws.agents = body
        settings.save(r.ws)
        await r.router.configure(body)
        return r.agents()

    @app.get("/api/agents/{agent_id}")
    async def agent(agent_id: str, r: Local):
        return {"twin_id": r.ws.workspace_id, **r.hosting.item(agent_id)}

    @app.get("/api/agents/{agent_id}/models")
    async def models(agent_id: str, r: Local, refresh: bool = False):
        return await r.hosting.get_models(agent_id, refresh)

    @app.patch("/api/agents/{agent_id}/models")
    async def update_models(agent_id: str, body: AgentModelsUpdateInput, r: Local):
        return await r.hosting.update_models(agent_id, **body.model_dump(exclude_unset=True))

    @app.post("/api/agents/{agent_id}/verify")
    async def verify(agent_id: str, body: AgentLinkInput, r: Local):
        return await r.hosting.verify(agent_id, body)

    @app.post("/api/agents/{agent_id}/link")
    @app.put("/api/agents/{agent_id}/link")
    async def link(agent_id: str, body: AgentLinkInput, r: Local):
        return await r.hosting.link(agent_id, body)

    @app.delete("/api/agents/{agent_id}/link")
    async def unlink(agent_id: str, r: Local, force: bool = False):
        return await r.hosting.unlink(agent_id, force)

    @app.post("/api/agents/{agent_id}/start")
    async def start(agent_id: str, r: Local, body: StartRequest | None = None):
        return await r.hosting.start(agent_id, switch=body.switch if body else False)

    @app.post("/api/agents/{agent_id}/stop")
    async def stop(agent_id: str, r: Local):
        return await r.hosting.stop(agent_id)

    @app.get("/api/agents/{agent_id}/connectors")
    async def managed(agent_id: str, r: Local):
        return {
            "twin_id": r.ws.workspace_id,
            "agent_id": agent_id,
            "agent_status": r.hosting.item(agent_id)["status"],
            "items": r.hosting.managed_connectors(agent_id),
        }

    @app.post("/api/agents/{agent_id}/connectors")
    async def assign(agent_id: str, body: ConnectorBatch, r: Local):
        ids = body.connector_ids or [body.connector_id]
        old = await r.hosting.update_bindings(ids, agent_id, reassign=body.reassign)
        return {
            "ok": True,
            "twin_id": r.ws.workspace_id,
            "agent_id": agent_id,
            "bound_connectors": r.hosting.item(agent_id)["bound_connectors"],
            "reassigned": [
                {"connector_id": cid, "previous_agent_id": prev}
                for cid, prev in old.items()
                if prev and prev != agent_id
            ],
        }

    @app.delete("/api/agents/{agent_id}/connectors/{connector_id}")
    async def unassign(agent_id: str, connector_id: str, r: Local):
        await r.hosting.update_bindings([connector_id], agent_id, remove=True)
        return {
            "ok": True,
            "twin_id": r.ws.workspace_id,
            "agent_id": agent_id,
            "connector_id": connector_id,
        }

    @app.post("/api/context/curate")
    async def curate(body: CurationInput, r: Local):
        return await r.curate_graph(body.source_text, body.focus)

    @app.post("/api/knowledge/recall")
    async def knowledge_recall(body: RecallInput, r: Local):
        return await r.recall_knowledge(body.query, body.zone, body.limit)

    @app.get("/api/context/graph")
    def graph(r: Local):
        return r.graph.graph()

    @app.get("/api/context/workbench")
    def workbench(r: Local):
        return r.graph.workbench()

    @app.post("/api/context/rebuild")
    def rebuild(r: Local):
        r.index_status = r.graph.rebuild_index()
        return r.index_status

    @app.get("/api/context/search")
    def search(r: Local, q: str = "", sender: str = "", limit: int = Query(20, ge=1, le=100)):
        return {"items": r.graph.search(q, sender, limit)}

    @app.get("/api/context/neighbors")
    def neighbors(r: Local, id: str):
        return {"items": r.graph.neighbors(id)}

    @app.get("/api/context/assemble")
    def assemble(
        r: Local, q: str = "", sender: str = "", max_tokens: int = Query(4000, ge=1, le=32000)
    ):
        return r.graph.assemble_context(q, sender, max_tokens, knowledge=r.knowledge.search(q))

    @app.get("/api/knowledge/sources")
    def sources(r: Local):
        return {"items": r.knowledge.list(), "adapters": [a.health_check() for a in ONLINE.values()]}

    @app.post("/api/knowledge/sources", status_code=201)
    def mount(r: Local, source: KnowledgeSource):
        uid = r.knowledge.register(source)
        return {"id": uid, **r.knowledge.sync(uid)}

    @app.post("/api/knowledge/sources/{uid}/sync")
    def sync(r: Local, uid: str):
        return r.knowledge.sync(uid)

    @app.patch("/api/knowledge/sources/{uid}")
    def scope(r: Local, uid: str, scope: Disclosure):
        r.knowledge.set_scope(uid, scope)
        return {"ok": True}

    @app.delete("/api/knowledge/sources/{uid}")
    def unmount(r: Local, uid: str):
        r.knowledge.remove(uid)
        return {"ok": True}

    @app.get("/api/knowledge/search")
    def recall(r: Local, q: str, zone: TrustZone = TrustZone.OWNER_SELF):
        return {"items": r.knowledge.search(q, zone)}

    @app.get("/api/registry")
    async def entries(r: Local):
        return {"items": r.registry.list()}

    @app.get("/api/registry/projection")
    async def project(r: Local, target: AgentName):
        return ProjectionCompiler().compile(target, r.registry.list())

    @app.post("/api/registry", status_code=201)
    async def create(r: Local, entry: Entry):
        return r.registry.put(entry, create=True)

    @app.get("/api/registry/{scope}/{uid}")
    async def get(r: Local, scope: Scope, uid: Slug):
        return r.registry.get(uid, scope)

    @app.put("/api/registry/{scope}/{uid}")
    async def update(r: Local, scope: Scope, uid: Slug, entry: Entry):
        if entry.scope != scope or entry.id != uid:
            raise ValueError("标识或作用域不匹配")
        return r.registry.put(entry)

    @app.patch("/api/registry/{scope}/{uid}")
    async def toggle(r: Local, scope: Scope, uid: Slug, body: Toggle):
        entry = r.registry.get(uid, scope)
        entry.enabled = body.enabled
        return r.registry.put(entry)

    @app.delete("/api/registry/{scope}/{uid}")
    async def delete(r: Local, scope: Scope, uid: Slug):
        r.registry.remove(uid, scope)
        return {"ok": True}

    app.mount(
        "/",
        StaticFiles(directory=Path(__file__).parents[1] / "web_static", html=True, check_dir=False),
        name="console",
    )
    return app
