"""Workspace-local console endpoints. No endpoint can submit an outbound action."""

from typing import Literal

from fastapi import APIRouter, Query
from pydantic import Field

from twinforge.config import Config, Slug
from twinforge.connectors.simulator import Simulator
from twinforge.reply_plugins.base import PluginId
from twinforge.reply_plugins.policy import Mode, Reference, account_scope


class Sync(Config):
    conversation_id: Reference
    opt_in: Literal[True]


class Preview(Config):
    text: str = Field(min_length=1, max_length=1000)
    reply: str = Field("好嘞", max_length=200)
    zone: Literal["internal_dm", "internal_group", "external"] = "internal_dm"
    relation: Literal["familiar_peer", "internal_general", "superior", "external_client", "unknown"] = (
        "familiar_peer"
    )
    batch_id: Slug = "demo"
    verified: bool = True
    material_access: bool = True
    no_reply: bool = False


def _catalog(r):
    from twinforge.reply_plugins.gif_reply.catalog import EmotionCatalog

    return EmotionCatalog(r.folder, account_scope(r.ws, r.audit))


def _index(r):
    from twinforge.reply_plugins.material_forward.history_index import SentMaterialIndex

    account = account_scope(r.ws, r.audit)
    if account and (r.folder / "sent_materials.db").exists():
        return SentMaterialIndex(
            r.audit, account, r.ws.reply_plugins.material_forward.options.history.backfill_days
        )


def mount(app, Local):
    router = APIRouter(prefix="/api/reply-plugins")

    @router.get("")
    async def configs(r: Local):
        return r.ws.reply_plugins

    @router.get("/emotions")
    async def emotions(r: Local):
        return [item.public() for item in _catalog(r).list()]

    @router.post("/emotions", status_code=201)
    async def create(r: Local, body: dict):
        return _catalog(r).save(body).public()

    @router.put("/emotions/{uid}")
    async def edit(r: Local, uid: Slug, body: dict):
        return _catalog(r).save(body, uid).public()

    @router.delete("/emotions/{uid}")
    async def delete(r: Local, uid: Slug):
        _catalog(r).delete(uid)
        return {"ok": True}

    @router.get("/material-index")
    async def stats(r: Local):
        index = _index(r)
        stats = index.stats() if index else {"total": 0, "latest_at_ms": None}
        return {
            **stats,
            "account_bound": bool(account_scope(r.ws, r.audit)),
            **r.ws.reply_plugins.material_forward.options.history.model_dump(),
        }

    @router.delete("/material-index/clear")
    async def clear(r: Local):
        if r.scheduler.plugins:
            r.scheduler.plugins.invalidate_history()
        index = _index(r)
        return {"cleared": index.clear() if index else 0}

    @router.post("/material-index/sync")
    async def sync(r: Local, body: Sync):
        from twinforge.reply_plugins.material_forward.history_index import sync_conversation

        return {"indexed": await sync_conversation(r, body.conversation_id)}

    @router.get("/reviews")
    async def reviews(r: Local):
        return r.scheduler.plugins.list_reviews() if r.scheduler.plugins else []

    @router.post("/reviews/{uid}/approve")
    async def approve(r: Local, uid: Slug):
        return {"status": await r.scheduler.approve_plugin(uid)}

    @router.post("/reviews/{uid}/reject")
    async def reject(r: Local, uid: Slug):
        if not r.scheduler.plugins:
            raise ValueError("插件已关闭")
        r.scheduler.plugins.take_review(uid, False)
        return {"status": "REJECTED"}

    @router.get("/audit")
    async def audit(r: Local, limit: int = Query(100, ge=1, le=200)):
        if not r.audit.rows("SELECT 1 FROM sqlite_master WHERE type='table' AND name='plugin_audit'"):
            return []
        return r.audit.actions.recent(limit)

    @router.post("/preview")
    async def preview(r: Local, body: Preview):
        from twinforge.reply_plugins.engine import PluginEngine
        from twinforge.reply_plugins.registry import BUILTINS

        ws = r.ws.model_copy(deep=True)
        for pid in BUILTINS:
            config = getattr(ws.reply_plugins, pid)
            config.enabled, config.mode = True, Mode.DRY_RUN
        sim = Simulator(
            ws.workspace_id, material_search=r.connectors.get("dingtalk").search_material_metadata
        )
        sim.recipient_verified = body.verified
        sim.material_access = body.material_access
        sim.relation_tier = body.relation
        event = sim.make(
            body.text,
            conversation_type="group" if body.zone == "internal_group" else "dm",
            trust_zone=body.zone,
        )
        engine = PluginEngine(ws, r.audit)
        try:
            turn = await engine.prepare_async(
                sim, [event], body.batch_id, knowledge=r.knowledge, live_kb=r.live_kb, preview=True
            )
            return {
                "decisions": engine.plan(turn, body.reply, blocked="NO_REPLY" if body.no_reply else "")
            }
        finally:
            engine.stop()

    @router.get("/{plugin_id}")
    async def config(r: Local, plugin_id: PluginId):
        return getattr(r.ws.reply_plugins, plugin_id)

    @router.put("/{plugin_id}")
    async def update(r: Local, plugin_id: PluginId, body: dict):
        return await r.update_reply_plugin(plugin_id, body)

    app.include_router(router)
