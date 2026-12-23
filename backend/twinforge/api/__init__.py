import asyncio
import html
import json
import re
import secrets
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

from fastapi import (
    Depends,
    FastAPI,
    HTTPException,
    Query,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi import Path as PathParam
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import Field, ValidationError, model_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware

from twinforge import __version__
from twinforge.config import (
    AgentLinkInput,
    AgentModelsUpdateInput,
    AgentName,
    CliProfile,
    Config,
    ConnectorReplyPolicyUpdate,
    DwsProfileId,
    GraphContextConfig,
    GraphMode,
    LiveKnowledgeSpace,
    ReplyBadgeUpdate,
    Routing,
    Settings,
    Slug,
    Workspace,
)
from twinforge.connectors import TrustZone
from twinforge.connectors.cli_manager import CLIPlatform
from twinforge.context.curation import MAX_SOURCE
from twinforge.context.vault_paths import browse_vault, validate_vault_path
from twinforge.knowledge import ONLINE, KnowledgeSource
from twinforge.knowledge import Scope as Disclosure
from twinforge.knowledge.ec_import import ECImport, parse_import
from twinforge.knowledge.ec_oauth import CALLBACK, redirect_origin
from twinforge.knowledge.ec_secrets import ECTestInput, EnterpriseContextUpdate, public_config
from twinforge.registry import Entry, ProjectionCompiler, Scope
from twinforge.runtime import Runtime
from twinforge.storage import AUDIT_TABLES, HostingError, now_ms, pagination_meta

from . import extensions, reply_plugins


def resolve_pagination(
    page: int | None = Query(None, ge=1),
    page_size: int | None = Query(None, ge=1, le=200),
    limit: int | None = Query(None, ge=1, le=500),
    offset: int | None = Query(None, ge=0),
):
    if page is not None and offset is not None:
        raise HTTPException(422, "不能同时指定 page 与 offset")
    if page_size and limit and page_size != limit:
        raise HTTPException(422, "page_size 与 limit 不能冲突")
    size = page_size or limit or (20 if page else 100)
    start = offset if offset is not None else ((page or 1) - 1) * size
    return {"page": start // size + 1, "page_size": size, "offset": start}


Paging = Annotated[dict, Depends(resolve_pagination)]


def audit_page(audit, table, paging):
    items, total = audit.query_page(table, limit=paging["page_size"], offset=paging["offset"])
    return items, pagination_meta(total, **paging)


class WorkspaceInput(Config):
    workspace_id: Slug
    display_name: str = Field(min_length=1, max_length=64)
    vault_path: Path | None = None


class SimulatorImageInput(Config):
    data_base64: str = Field("", max_length=12_000_000, repr=False, exclude=True)
    mime_type: str | None = Field(None, max_length=64)
    filename: str = Field("", max_length=128)
    simulate_download_failure: bool = False


class SimulatorContextMessage(Config):
    role: Literal["self", "other", "assistant"]
    text: str = Field(min_length=1, max_length=2000, pattern=r"\S")
    sender_name: str = Field("", max_length=64)
    age_seconds: int = Field(180, ge=1, le=86400)


class SimulatorConversation(Config):
    conversation_id: str = Field("demo-dm", min_length=1, max_length=128)
    conversation_type: Literal["dm", "group"] = "dm"
    sender_display_name: str | None = Field(None, max_length=64)
    trust_zone: TrustZone | None = None


class SimulatorSeedRequest(SimulatorConversation):
    messages: list[SimulatorContextMessage] = Field(min_length=1, max_length=20)


class Simulation(SimulatorConversation):
    choice_id: str | None = Field(None, pattern=r"^[a-f0-9]{32}$")
    media_outcome: Literal["SENT", "FAILED", "DELIVERY_UNKNOWN"] | None = None
    relation_tier: (
        Literal["familiar_peer", "internal_general", "superior", "external_client", "unknown"] | None
    ) = None
    sender_type: Literal["user", "bot", "digital_employee", "app", "system", "assistant", "unknown"] = (
        "user"
    )
    message_type: str = Field("text", pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,39}$")
    images: list[SimulatorImageInput] = Field(default_factory=list, max_length=8)
    context_messages: list[SimulatorContextMessage] = Field(default_factory=list, max_length=20)
    sender_id: str = Field("guest", min_length=1, max_length=128)
    event_id: str | None = Field(None, min_length=1, max_length=128)
    message_id: str | None = Field(None, min_length=1, max_length=128)
    text: str = Field("", max_length=4000)
    mention: bool = True
    is_read: bool = False
    silence_sec: float | None = Field(None, ge=1, le=600)


class StartRequest(Config):
    switch: bool = False


class RecallInput(Config):
    agent_id: AgentName | None = None
    query: str = Field(min_length=1, max_length=4000, pattern=r"\S")
    zone: TrustZone = TrustZone.OWNER_SELF
    limit: int = Field(5, ge=1, le=20)


class LiveSpaceSearchInput(Config):
    query: str = Field(min_length=1, max_length=4000, pattern=r"\S")
    space_ids: list[Slug] | None = Field(None, max_length=20)
    cli_profile: CliProfile = None
    zone: TrustZone = TrustZone.OWNER_SELF
    bypass_trigger: bool = True
    read_body: bool = True


class CurationInput(Config):
    agent_id: AgentName | None = None
    source_text: str = Field(min_length=1, max_length=MAX_SOURCE, pattern=r"\S")
    focus: str = Field("entities_and_relations", max_length=100)


class GraphConfigUpdate(Config):
    mode: GraphMode | None = None
    graph_mode: GraphMode | None = None
    vault_path: str | None = Field(None, min_length=1, max_length=1024)
    auto_curate_on_agent_start: bool | None = None
    create_if_missing: bool = False
    init_skeleton: bool = True
    owner_entity_id: str | None = Field(None, max_length=256)
    readonly_habits_file: str | None = None
    readonly_style_file: str | None = None
    readonly_ledger_file: str | None = None
    extract_ledger_from_messages: bool | None = None
    ledger_max_items_per_bucket: int | None = Field(None, ge=10, le=200)

    @model_validator(mode="after")
    def require_field(self):
        if self.graph_mode is not None:
            if self.mode and self.mode != self.graph_mode:
                raise ValueError("graph_mode 与 mode 不能冲突")
            self.mode = self.graph_mode
        fields = ("vault_path", "auto_curate_on_agent_start", *GraphContextConfig.model_fields)
        if all(getattr(self, key) is None for key in fields):
            raise ValueError("请至少提供一个配置项")
        return self


class AutoCurateInput(Config):
    agent_id: AgentName | None = None
    focus: str = Field("entities_and_relations", max_length=100)
    wait: bool = True


class CLIConnectRequest(Config):
    profile: DwsProfileId | None = None
    identity: Literal["auto", "user", "bot"] | None = None


class BindingInput(Config):
    agent_id: str
    reassign: bool = True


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


EC_PATHS = ("/api/knowledge/enterprise-context", "/api/context/ec/oauth/")


def _callback_page(ok, message, *, origin=None, workspace=None, mcp=False, **identity):
    nonce = secrets.token_urlsafe(24)
    payload = json.dumps(
        {
            "type": "twinforge:mcp-oauth-callback" if mcp else "twinforge:ec-oauth-callback",
            **identity,
            "ok": ok,
            "workspace": workspace,
            "message": message,
        }
    ).replace("<", "\\u003c")
    target = json.dumps(origin).replace("<", "\\u003c")
    title = "授权成功" if ok else "授权未完成"
    content = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} · TwinForge</title>
<style nonce="{nonce}">
body {{margin: 12vh auto; max-width: 30rem; padding: 1.5rem; font: 16px/1.65 system-ui; color: #23354c}}
button {{background:#185c55;color:white;border:0;border-radius:.5rem;padding:.75rem 1.2rem;cursor:pointer}}
</style></head><body>
<main><strong>TwinForge · {"MCP" if mcp else "EC MCP"}</strong><h1>{title}</h1><p>{html.escape(message)}。</p>
<p>您可以关闭此窗口并返回 TwinForge。</p><button type="button">关闭窗口</button></main>
<script nonce="{nonce}">
history.replaceState(null, "", location.pathname);
document.querySelector("button").onclick = () => window.close();
const target = {target};
if (window.opener && target) window.opener.postMessage({payload}, target);
if ({json.dumps(ok)}) setTimeout(() => window.close(), 1200);
</script></body></html>"""
    return HTMLResponse(
        content,
        status_code=200 if ok else 400,
        headers={
            "Content-Security-Policy": f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; frame-ancestors 'none'",
            "Referrer-Policy": "no-referrer",
        },
    )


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

    app = FastAPI(
        title="TwinForge", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None
    )
    app.state.runtimes = runtimes
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver", "[::1]"]
    )

    @app.middleware("http")
    async def protect(request: Request, call_next):
        callback = request.method == "GET" and request.url.path in (CALLBACK, extensions.CALLBACK)
        if not callback and not same_host(request):
            return JSONResponse({"detail": "仅允许同源访问"}, 403)
        is_mcp = request.url.path.startswith("/api/registry/mcp")
        bounded = is_mcp or request.url.path.startswith(EC_PATHS)
        if bounded or request.url.path.startswith("/api/simulator/"):
            limit = 256 * 1024 if bounded else 20 * 1024 * 1024
            label = "MCP" if is_mcp else "EC"
            oversized = f"{label} 请求不能超过 256 KiB" if bounded else "模拟器请求不能超过 20 MiB"
            length = request.headers.get("content-length", "0")
            if not length.isdecimal() or len(length) > 12 or int(length) > limit:
                return JSONResponse({"detail": oversized}, 413)
            chunks, size = [], 0
            async for chunk in request.stream():
                size += len(chunk)
                if size > limit:
                    return JSONResponse({"detail": oversized}, 413)
                chunks.append(chunk)
            # BaseHTTPMiddleware replays the cached body to FastAPI, including chunked uploads.
            request._body = b"".join(chunks)
        if (
            request.method in ("POST", "PUT", "PATCH")
            and request.headers.get("content-type", "").split(";")[0] != "application/json"
            and await request.body()
        ):
            return JSONResponse({"detail": "需要 JSON 请求"}, 415)
        try:
            response = await call_next(request)
        except OSError:
            if not request.url.path.startswith(
                ("/api/registry", "/api/skills-hub", "/api/agents/extensions")
            ) and not (
                request.url.path.startswith("/api/agents/")
                and ("/skills" in request.url.path or "/mcps" in request.url.path)
            ):
                raise
            return JSONResponse(
                {
                    "code": "EXTENSION_STORAGE_ERROR",
                    "detail": "无法读写扩展文件，请检查目录、权限与可用空间",
                },
                422,
            )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    @app.exception_handler(ValidationError)
    async def validation(request, exc):
        if request.url.path.startswith("/api/registry/mcp"):
            detail = "请检查服务标识、地址、鉴权、启动参数及环境变量引用"
            for error in exc.errors():
                msg = error["msg"].removeprefix("Value error, ")
                if error["type"] == "value_error" and msg.startswith(
                    ("MCP ", "不能覆盖", "请求头", "凭据仅可", "服务地址", "需要启动")
                ):
                    detail = msg
                    break
            return JSONResponse({"detail": detail, "code": "INVALID_MCP_CONFIG"}, 422)
        if request.url.path.startswith(EC_PATHS):
            for error in exc.errors():
                message = error["msg"].removeprefix("Value error, ")
                if error["type"] == "value_error" and message.startswith(
                    (
                        "MCP ",
                        "启用 EC",
                        "主 EC",
                        "工具白名单",
                        "首选工具",
                        "不能覆盖",
                        "密钥请求头",
                        "请求头",
                    )
                ):
                    return JSONResponse({"detail": message}, 422)
            return JSONResponse({"detail": "请检查服务地址、请求头、名称与权限设置"}, 422)
        if request.url.path == "/api/orchestration/reply-badge" or request.url.path.endswith(
            "/reply-policy"
        ):
            for error in exc.errors():
                if error["type"] == "value_error":
                    return JSONResponse({"detail": error["msg"].removeprefix("Value error, ")}, 422)
        if request.url.path.startswith("/api/simulator/") and any(
            "images" in error["loc"] for error in exc.errors()
        ):
            return JSONResponse({"detail": "请检查图片数量、编码和大小"}, 400)
        return JSONResponse({"detail": "参数格式不正确，请检查输入及凭据引用"}, 422)

    @app.exception_handler(HostingError)
    async def hosting_error(request, exc):
        if request.url.path.startswith(EC_PATHS) and exc.code == "UNKNOWN_WORKSPACE":
            return JSONResponse({"code": exc.code, "detail": "未知工作区"}, exc.status_code)
        return JSONResponse(exc.payload, exc.status_code)

    @app.exception_handler(ValueError)
    async def invalid(request, exc):
        if request.url.path.startswith("/api/agents/") and request.url.path.endswith(
            ("/link", "/verify", "/token")
        ):
            return JSONResponse({"detail": "请检查链接参数和凭据", "code": "INVALID_AGENT_CONFIG"}, 422)
        if request.url.path.startswith("/api/registry/mcp"):
            return JSONResponse(
                {"detail": "请检查服务地址和输入参数", "code": "INVALID_MCP_CONFIG"}, 422
            )
        if request.url.path.startswith(EC_PATHS):
            return JSONResponse({"detail": "连接器参数无效，请检查输入"}, 422)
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

    extensions.mount(app, Local, _callback_page)
    reply_plugins.mount(app, Local)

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
        if data.vault_path is not None:
            data.vault_path = validate_vault_path(
                data.vault_path, settings_home=settings.home, allow_sample=True, must_exist=True
            )
        ws = Workspace(**data.model_dump(exclude_none=True))
        if not ws.vault_path.is_dir():
            raise ValueError("图谱目录不存在")
        settings.save(ws)
        runtime = Runtime(settings, ws)
        await runtime.start(new_workspace=True)
        runtimes[ws.workspace_id] = runtime
        return runtime.health()

    @app.get("/api/health")
    async def health(r: Local):
        return r.health()

    @app.get("/api/audit")
    def audit(
        r: Local,
        paging: Paging,
        tab: Literal["events", "decisions", "outbound", "feedback"] | None = None,
    ):
        if tab:
            items, meta = audit_page(r.audit, tab, paging)
            return {"tab": tab, "items": items, tab: items, **meta}
        result, pagination = {}, {}
        for table in AUDIT_TABLES:
            result[table], pagination[table] = audit_page(r.audit, table, paging)
        return {**result, "pagination": pagination, **pagination["events"]}

    @app.get("/api/events")
    def events(r: Local, paging: Paging, request: Request, response: Response, envelope: bool = False):
        items, meta = audit_page(r.audit, "events", paging)
        if envelope or {"offset", "page", "page_size"}.intersection(request.query_params):
            return {"items": items, **meta}
        for key in ("total", "page", "page_size", "total_pages", "has_more"):
            header = "Total-Count" if key == "total" else key.replace("_", "-").title()
            response.headers[f"X-{header}"] = str(meta[key]).lower()
        return items

    @app.get("/api/traces/{trace_id}")
    def trace(r: Local, trace_id: str = PathParam(pattern=r"^[a-zA-Z0-9_-]{1,128}$")):
        detail = r.audit.trace(trace_id)
        if not detail:
            raise HostingError(404, "TRACE_NOT_FOUND", "未找到该追踪记录", trace_id=trace_id)
        return {"twin_id": r.ws.workspace_id, **detail}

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
        items = r.connectors.describe(
            r.hosting.managed_connectors(), r.ws.simulator.reply_policy.silence_seconds
        )
        return [
            {**item, **r.connector_rule(item["id"]), "cli": r.cli_manager.status(item["id"])}
            for item in items
        ]

    @app.get("/api/connectors/{connector_id}/reply-policy")
    async def connector_policy(connector_id: str, r: Local):
        return r.connector_rule(connector_id)

    @app.patch("/api/connectors/{connector_id}/reply-policy")
    @app.put("/api/connectors/{connector_id}/reply-policy")
    async def save_policy(connector_id: str, body: ConnectorReplyPolicyUpdate, r: Local):
        return await r.update_connector_policy(connector_id, body)

    @app.get("/api/connectors/{connector_id}/pauses")
    async def pauses(
        connector_id: str, r: Local, conversation_id: str | None = Query(None, min_length=1)
    ):
        r.scheduler.connector_policy(connector_id)
        items = r.hosting_store.list_takeover_pauses(
            connector_id, r.audit.hash(conversation_id) if conversation_id else None
        )
        return {
            "twin_id": r.ws.workspace_id,
            "connector_id": connector_id,
            "count": len(items),
            "items": items,
        }

    @app.delete("/api/connectors/{connector_id}/pauses")
    async def clear_pauses(
        connector_id: str, r: Local, conversation_id: str | None = Query(None, min_length=1)
    ):
        r.scheduler.connector_policy(connector_id)
        cleared = r.hosting_store.clear_takeover_pauses(
            connector_id, r.audit.hash(conversation_id) if conversation_id else None
        )
        r.scheduler.publish_pause(connector_id)
        return {"ok": True, "cleared": cleared}

    @app.get("/api/connectors/cli/status")
    async def cli_status(r: Local, refresh: bool = False):
        if refresh:
            await r.cli_manager.probe_all()
        return {
            "twin_id": r.ws.workspace_id,
            "items": [r.cli_manager.status(p) for p in ("dingtalk", "feishu")],
        }

    @app.post("/api/connectors/{platform}/cli/install", status_code=202)
    async def cli_install(platform: CLIPlatform, r: Local, body: Config | None = None):
        status = await r.cli_manager.start_install(platform)
        return {"ok": True, "twin_id": r.ws.workspace_id, "status": status}

    @app.post("/api/connectors/{platform}/cli/connect")
    async def cli_connect(platform: CLIPlatform, r: Local, body: CLIConnectRequest | None = None):
        status = await r.cli_manager.connect(platform, **(body or CLIConnectRequest()).model_dump())
        return {
            "ok": True,
            "twin_id": r.ws.workspace_id,
            "status": status,
            "binding": r.hosting.resolve_route(platform),
        }

    @app.post("/api/connectors/{platform}/cli/disconnect")
    async def cli_disconnect(platform: CLIPlatform, r: Local, body: Config | None = None):
        status = await r.cli_manager.disconnect(platform)
        return {"ok": True, "twin_id": r.ws.workspace_id, "status": status}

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
            "previous_agent_connectors": r.hosting.item(old[connector_id])["bound_connectors"]
            if old[connector_id]
            else [],
            "agent_connectors": r.hosting.item(body.agent_id)["bound_connectors"],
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
            await r.ingest_event(event)
        return {"code": 0}

    @app.post("/api/simulator/seed")
    async def seed_history(body: SimulatorSeedRequest, r: Local):
        return {"ok": True, "seeded": r.scheduler.seed_simulator(body, body.messages)}

    @app.delete("/api/simulator/history")
    async def clear_history(
        r: Local, conversation_id: str = Query("demo-dm", min_length=1, max_length=128)
    ):
        return {"ok": True, "cleared": r.clear_simulator_history(conversation_id)}

    @app.post("/api/simulator/{action}")
    async def simulate(
        action: Literal["inbound", "reply", "read", "recall"], body: Simulation, r: Local
    ):
        if body.choice_id and (
            action != "inbound"
            or body.images
            or body.context_messages
            or not re.fullmatch("[1-9]", body.text.strip())
        ):
            raise ValueError("请选择一项材料")
        if action == "inbound" and not body.text.strip() and not body.images:
            raise ValueError("请输入消息或附带图片")
        if action != "inbound" and body.images:
            raise ValueError("仅入站消息可以附带图片")
        if action != "inbound" and body.context_messages:
            raise ValueError("仅入站消息可以附带前文")
        e = r.simulator.make(
            **body.model_dump(exclude={"silence_sec", "images", "context_messages"}), action=action
        )
        e.blocks.extend(r.simulator.stage_images(body.images, r.ws.media))
        result = None
        try:
            result = await r.scheduler.inbound(
                e, body.silence_sec, context_messages=body.context_messages
            )
            return result
        finally:
            if not result or result["status"] != "pending":
                r.simulator.release_media([e])

    @app.get("/api/simulator/history")
    async def history(
        r: Local,
        conversation_id: str = "demo-dm",
        limit: int | None = Query(None, ge=1, le=500),
        before_seq: int | None = Query(None, ge=1),
    ):
        plugins = r.scheduler.plugins
        return {
            **r.simulator.history_page(conversation_id, limit, before_seq),
            "active_choices": plugins.choices.active_options("simulator", conversation_id)
            if plugins
            else {},
            "pending": r.scheduler.state(conversation_id),
            "takeover_pause": r.scheduler.pause_for(("simulator", conversation_id)),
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
        r.save_workspace(agents=body)
        r.ws.agents = body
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

    @app.post("/api/agents/{agent_id}/test")
    async def smoke_test(r: Local, agent_id: str):
        return await r.hosting.smoke_test(agent_id)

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

    @app.delete("/api/agents/{agent_id}/token")
    async def clear_token(agent_id: str, r: Local):
        return await r.hosting.clear_ma_token(agent_id)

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

    @app.get("/api/orchestration/reply-badge")
    async def reply_badge(r: Local, response: Response):
        response.headers["Deprecation"] = "true"
        return r.reply_badge_config()

    @app.put("/api/orchestration/reply-badge")
    async def save_reply_badge(body: ReplyBadgeUpdate, r: Local, response: Response):
        response.headers["Deprecation"] = "true"
        return await r.update_reply_badge(body)

    @app.get("/api/graph/config")
    def graph_config(r: Local):
        return r.graph_config()

    @app.put("/api/graph/config")
    async def save_graph_config(body: GraphConfigUpdate, r: Local):
        return await r.update_graph_config(body)

    @app.get("/api/graph/browse")
    def browse(r: Local, path: str | None = None, show_hidden: bool = False):
        return browse_vault(
            path, settings_home=settings.home, current_vault=r.ws.vault_path, show_hidden=show_hidden
        )

    @app.post("/api/graph/curate/auto")
    async def auto_curate(r: Local, body: AutoCurateInput | None = None):
        body = body or AutoCurateInput()
        await r.trigger_auto_curation(
            "manual", focus=body.focus, wait=body.wait, agent_id=body.agent_id
        )
        data = {"ok": True, "twin_id": r.ws.workspace_id, "curation": r.curation_status.model_dump()}
        if not body.wait:
            return JSONResponse(data, 202)
        return {**data, "index_status": r.index_status}

    @app.post("/api/graph/curate")
    @app.post("/api/context/curate")
    async def curate(body: CurationInput, r: Local):
        return await r.curate_graph(body.source_text, body.focus, body.agent_id)

    @app.post("/api/knowledge/recall")
    async def knowledge_recall(body: RecallInput, r: Local):
        return await r.recall_knowledge(body.query, body.zone, body.limit, body.agent_id)

    @app.get("/api/context/graph")
    def graph(r: Local):
        return r.graph.graph()

    @app.get("/api/context/workbench")
    def workbench(r: Local):
        return r.workbench()

    @app.get("/api/context/ledger")
    def ledger(
        r: Local,
        bucket: Literal["todo", "watch", "done"],
        page: int = Query(1, ge=1),
        page_size: int = Query(20, ge=1, le=200),
    ):
        return r.graph.ledger_page(bucket, page=page, page_size=page_size, audit=r.audit)

    @app.post("/api/context/rebuild")
    async def rebuild(r: Local):
        return await r.rebuild_graph()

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

    @app.get("/api/knowledge/live-spaces")
    def live_spaces(r: Local):
        return r.live_spaces()

    @app.post("/api/knowledge/live-spaces", status_code=201)
    async def add_space(r: Local, body: LiveKnowledgeSpace):
        return await r.add_live_space(body)

    @app.put("/api/knowledge/live-spaces/{space_id}")
    async def replace_space(r: Local, space_id: Slug, body: LiveKnowledgeSpace):
        return await r.update_live_space(space_id, body.model_dump(exclude_unset=True), replace=True)

    @app.patch("/api/knowledge/live-spaces/{space_id}")
    async def patch_space(r: Local, space_id: Slug, body: dict):
        return await r.update_live_space(space_id, body)

    @app.delete("/api/knowledge/live-spaces/{space_id}")
    async def remove_space(r: Local, space_id: Slug):
        return await r.update_live_space(space_id, None)

    @app.post("/api/knowledge/live-spaces/search")
    async def search_spaces(r: Local, body: LiveSpaceSearchInput):
        return await r.search_live_spaces(body)

    @app.post("/api/context/ec/oauth/start")
    async def start_ec_oauth(request: Request, r: Local, body: extensions.OAuthStart | None = None):
        return await r.start_ec_oauth(extensions.origin_for(request, body))

    @app.get(CALLBACK, response_class=HTMLResponse)
    async def ec_oauth_callback(request: Request):
        query = request.query_params
        state = query.get("state")
        matches = []
        for runtime in runtimes.values():
            pending = runtime.ec_oauth.find_pending(runtime.ws.enterprise_context, state)
            if pending:
                matches.append((runtime, pending))
        if len(matches) != 1 or len(query.getlist("state")) != 1:
            return _callback_page(False, "授权链接无效或已过期，请重新发起授权")
        runtime, pending = matches[0]
        try:
            origin = redirect_origin(pending.opener_origin)
        except HostingError:
            return _callback_page(False, "回调地址无效，请重新发起授权")
        code = query.get("code") if len(query.getlist("code")) == 1 else None
        try:
            ok, message = await runtime.complete_ec_oauth_callback(state, code, query.get("error"))
        except (HostingError, ValueError, OSError):
            ok, message = False, "无法保存授权，请检查本机权限后重试"
        return _callback_page(ok, message, origin=origin, workspace=runtime.ws.workspace_id)

    @app.post("/api/context/ec/oauth/disconnect")
    async def disconnect_ec_oauth(r: Local):
        return await r.disconnect_ec_oauth()

    @app.get("/api/knowledge/enterprise-context")
    async def enterprise_context(r: Local):
        return public_config(r.ws.enterprise_context)

    @app.put("/api/knowledge/enterprise-context")
    async def save_enterprise_context(r: Local, body: EnterpriseContextUpdate):
        return public_config(await r.set_enterprise_context(body))

    @app.post("/api/knowledge/enterprise-context/parse-json")
    async def parse_enterprise_context(r: Local, body: ECImport):
        return parse_import(body, r.ws.enterprise_context)

    @app.post("/api/knowledge/enterprise-context/import-json")
    async def import_enterprise_context(r: Local, body: ECImport):
        return public_config(await r.set_enterprise_context(body))

    @app.post("/api/knowledge/enterprise-context/test")
    async def test_enterprise_context(r: Local, body: ECTestInput | None = None):
        return await r.test_enterprise_context(body or ECTestInput())

    @app.get("/api/knowledge/enterprise-context/status")
    async def enterprise_context_status(r: Local):
        return r.enterprise_context_status()

    @app.get("/api/knowledge/sources")
    def sources(r: Local):
        adapters = [a.health_check() for a in ONLINE.values()]
        if any(s.enabled for s in r.ws.live_knowledge_spaces):
            for adapter in adapters:
                if adapter["type"] == "dingtalk_doc":
                    adapter.update(available=True, status="已接入 · 询时检索")
        return {"items": r.knowledge.list(), "adapters": adapters}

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
        result = r.registry.put(entry, create=True)
        r.extensions.updated()
        return result

    @app.get("/api/registry/{scope}/{uid}")
    async def get(r: Local, scope: Scope, uid: Slug):
        return r.registry.get(uid, scope)

    @app.put("/api/registry/{scope}/{uid}")
    async def update(r: Local, scope: Scope, uid: Slug, entry: Entry):
        if entry.scope != scope or entry.id != uid:
            raise ValueError("标识或作用域不匹配")
        old = r.registry.get(uid, scope)
        protected = old.kind == "mcp" and (
            old.headers or old.secret_configured or old.auth_type == "oauth"
        )
        if protected and (
            entry.kind != old.kind
            or any(
                getattr(entry, k) != getattr(old, k)
                for k in (
                    "auth_type",
                    "api_key_header",
                    "url",
                    "headers",
                    "secret_configured",
                    "transport",
                )
            )
        ):
            raise HostingError(422, "INVALID_MCP_CONFIG", "请通过 MCP 配置表单更新鉴权及地址")
        result = r.registry.put(entry)
        r.extensions.updated()
        return result

    @app.patch("/api/registry/{scope}/{uid}")
    async def toggle(r: Local, scope: Scope, uid: Slug, body: Toggle):
        entry = r.registry.get(uid, scope)
        entry.enabled = body.enabled
        result = r.registry.put(entry)
        r.extensions.updated()
        return result

    @app.delete("/api/registry/{scope}/{uid}")
    async def delete(r: Local, scope: Scope, uid: Slug):
        await r.extensions.remove(scope, uid)
        return {"ok": True}

    app.mount(
        "/",
        StaticFiles(directory=Path(__file__).parents[1] / "web_static", html=True, check_dir=False),
        name="console",
    )
    return app
