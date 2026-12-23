"""Agent extension endpoints. Register specific paths before legacy registry routes."""

from typing import Literal

from fastapi import Query, Request
from pydantic import Field

from twinforge.config import Config, Slug
from twinforge.knowledge.ec_oauth import redirect_origin
from twinforge.registry import Scope
from twinforge.registry.mcp_config import JsonInput, McpTestInput, McpUpsertInput, parse_json
from twinforge.registry.mcp_oauth import CALLBACK
from twinforge.registry.mcp_probe import policy
from twinforge.registry.mcp_secrets import invalid
from twinforge.storage import HostingError


class Download(Config):
    source: str
    skill_id: str
    subdir: str | None = None
    overwrite: bool = False
    install_to_agent_id: str | None = None


class Install(Config):
    skill_id: str
    source: str | None = None
    subdir: str | None = None
    origin: Literal["library", "skills_sh", "registry"] | None = Field(None, alias="from")
    scope: Scope | None = None


class Sync(Config):
    include_secrets: bool = False


class OAuthStart(Config):
    redirect_origin: str | None = None


def origin_for(request, body):
    origin = request.headers.get("origin")
    raw = body.redirect_origin if body else None
    target = redirect_origin(
        raw if raw is not None else origin or f"{request.url.scheme}://{request.headers['host']}"
    )
    if origin and redirect_origin(origin) != target:
        raise HostingError(422, "INVALID_REDIRECT_ORIGIN", "回调地址必须与本机控制台同源")
    return target


def mount(app, Local, callback_page):
    @app.get("/api/agents/extensions/summary")
    def summary(r: Local):
        return r.extensions.summary()

    @app.get("/api/agents/{agent_id}/mcps")
    async def mcps(r: Local, agent_id: str):
        return r.extensions.mcps(agent_id)

    @app.post("/api/registry/mcp", status_code=201)
    async def create(r: Local, body: McpUpsertInput):
        return await r.extensions.upsert(body, True)

    @app.put("/api/registry/mcp/{scope}/{uid}")
    async def edit(r: Local, scope: Scope, uid: Slug, body: McpUpsertInput):
        if body.scope != scope or body.id != uid:
            raise invalid("标识或作用域不匹配")
        return await r.extensions.upsert(body, False)

    @app.post("/api/registry/mcp/parse-json")
    async def parse(r: Local, body: JsonInput):
        return parse_json(body)[0]

    @app.post("/api/registry/mcp/test")
    async def test(r: Local, body: McpTestInput):
        return await r.extensions.test(body)

    @app.post("/api/registry/mcp/{scope}/{uid}/oauth/start")
    async def start(
        request: Request, r: Local, scope: Scope, uid: Slug, body: OAuthStart | None = None
    ):
        entry = r.extensions.mcp(scope, uid)
        if entry.auth_type != "oauth":
            raise HostingError(409, "MCP_AUTH_TYPE_NOT_OAUTH", "请选择 OAuth 2.0 并保存")
        return await r.extensions.manager(scope, uid).start_auth(
            policy(entry), origin_for(request, body)
        )

    @app.get(CALLBACK)
    async def callback(request: Request):
        query = request.query_params
        state = query.get("state")
        matches = []
        if len(query.getlist("state")) == 1:
            for r in app.state.runtimes.values():
                for entry in r.registry.list():
                    if entry.kind != "mcp" or entry.auth_type != "oauth":
                        continue
                    manager = r.extensions.manager(entry.scope, entry.id)
                    pending = manager.find_pending(policy(entry), state)
                    if pending and manager.owners.get(state) == r.ws.workspace_id:
                        matches.append((r, entry, manager, pending))
        if len(matches) != 1:
            return callback_page(False, "授权链接无效或已过期，请重新发起授权", mcp=True)
        r, entry, manager, pending = matches[0]
        origin = redirect_origin(pending.opener_origin)
        code = query.get("code") if len(query.getlist("code")) == 1 else None
        try:
            ok, message = await manager.complete_callback(
                policy(entry), state, code, query.get("error")
            )
        except (HostingError, ValueError, OSError):
            ok, message = False, "无法保存授权，请检查本机权限后重试"
        return callback_page(
            ok,
            message,
            mcp=True,
            origin=origin,
            workspace=r.ws.workspace_id,
            scope=entry.scope,
            id=entry.id,
        )

    @app.post("/api/registry/mcp/{scope}/{uid}/oauth/disconnect")
    async def disconnect(r: Local, scope: Scope, uid: Slug):
        entry = r.extensions.mcp(scope, uid)
        manager = r.extensions.manager(scope, uid)
        await manager.clear()
        r.extensions.probes.pop((scope, uid), None)
        r.extensions.updated()
        return {"ok": True, "oauth": manager.public_status(policy(entry))}

    @app.post("/api/agents/{agent_id}/mcps/{scope}/{uid}/sync")
    async def sync(r: Local, agent_id: str, scope: Scope, uid: Slug, body: Sync | None = None):
        ext = r.extensions
        return ext.sync(ext.agent(agent_id), ext.mcp(scope, uid), body and body.include_secrets)

    @app.delete("/api/agents/{agent_id}/mcps/{uid}/sync")
    async def unsync(r: Local, agent_id: str, uid: str, allow_external: bool = False):
        result = r.extensions.agent(agent_id).remove(uid, allow_external)
        r.extensions.updated(agent_id)
        return result

    @app.get("/api/skills-hub/popular")
    async def popular(
        r: Local, page: int = Query(0, ge=0), refresh: bool = False, agent_id: str | None = None
    ):
        ext = r.extensions
        target = ext.target(agent_id) if agent_id else None
        return ext.catalog(await ext.hub.popular(page, refresh), target)

    @app.get("/api/skills-hub/search")
    async def search(
        r: Local,
        q: str = Query(max_length=256),
        limit: int = 20,
        refresh: bool = False,
        agent_id: str | None = None,
    ):
        ext = r.extensions
        target = ext.target(agent_id) if agent_id else None
        return ext.catalog(await ext.hub.search(q, limit, refresh), target)

    @app.post("/api/skills-hub/download", status_code=201)
    async def download(r: Local, body: Download):
        return await r.extensions.download(
            body.source, body.skill_id, body.subdir, body.overwrite, body.install_to_agent_id
        )

    @app.get("/api/skills-hub/library")
    async def library(r: Local):
        return {"items": list(r.extensions.library.list().values())}

    @app.delete("/api/skills-hub/library/{skill_id}")
    async def delete_skill(r: Local, skill_id: str):
        r.extensions.library.remove(skill_id)
        r.extensions.updated()
        return {"ok": True, "skill_id": skill_id}

    @app.get("/api/agents/{agent_id}/skills")
    async def skills(r: Local, agent_id: str, refresh: bool = False):
        return {
            "twin_id": r.ws.workspace_id,
            **r.extensions.library.scan_agent_skills(r.extensions.target(agent_id)),
        }

    @app.get("/api/agents/{agent_id}/skills/{skill_id}/preview")
    async def preview(r: Local, agent_id: str, skill_id: str):
        return r.extensions.library.preview(r.extensions.target(agent_id), skill_id)

    @app.post("/api/agents/{agent_id}/skills/install")
    async def install(r: Local, agent_id: str, body: Install):
        ext = r.extensions
        target = ext.target(agent_id)
        partial = False
        if body.origin == "skills_sh" or (body.source and not body.origin):
            result = await ext.download(body.source, body.skill_id, body.subdir, aid=agent_id)
            item = result["installed"]
            partial = result["partial_fallback"]
        else:
            item = ext.library.install(target, body.skill_id, body.origin, body.scope)
            ext.updated(agent_id)
        return {"ok": True, "agent_id": agent_id, "item": item, "partial_fallback": partial}

    @app.delete("/api/agents/{agent_id}/skills/{skill_id}")
    async def uninstall(
        r: Local,
        agent_id: str,
        skill_id: str,
        allow_external: bool = False,
        location: Literal["primary", "compat"] | None = None,
    ):
        result = r.extensions.library.uninstall_agent_skill(
            r.extensions.target(agent_id), skill_id, allow_external, location
        )
        r.extensions.updated(agent_id)
        return result
