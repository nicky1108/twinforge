import asyncio
from unittest.mock import AsyncMock

import pytest
from twinforge.agents import AgentResponse
from twinforge.reply_plugins.gif_reply.catalog import EmotionCatalog
from twinforge.reply_plugins.gif_reply.selector import sample, scene_for, select
from twinforge.storage import now_ms


@pytest.mark.parametrize(
    "topic",
    [
        "人事",
        "财务",
        "合同",
        "审批",
        "报价",
        "投诉",
        "事故",
        "紧急",
        "不开心",
        "待办",
        "材料",
        "文件",
        "薪酬",
        "报销",
        "提交",
    ],
)
def test_hard_deny(topic):
    assert not scene_for("哈哈" + topic, "好嘞")[0]


def test_closed_and_seeded():
    for flag in ("no_reply", "takeover", "material_request"):
        assert not scene_for("哈哈", "好嘞", **{flag: True})[0]
    selected = [n for n in range(2000) if sample(str(n)) < 0.25]
    assert 425 < len(selected) < 575
    assert selected == [n for n in range(2000) if sample(str(n)) < 0.25]


async def test_tiers_badge_and_catalog(runtime):
    r = runtime
    await r.update_reply_plugin(
        "gif_reply", {"enabled": True, "mode": "live", "options": {"probability": 1}}
    )
    sim = r.simulator
    engine = r.scheduler.plugins
    for tier in ("internal_general", "superior", "external_client", "unknown", "familiar_peer"):
        sim.relation_tier = tier
        turn = engine.prepare(sim, [sim.make("哈哈")], "batch")
        (summary,) = engine.plan(turn, "好嘞")
        assert summary["decision"] == ("text_then_gif" if tier == "familiar_peer" else "skip")
    ctx = turn.ctx
    (asset,) = sim.simulated_emotions()
    catalog = EmotionCatalog(r.folder, ctx.account)
    catalog.save(asset.model_dump())
    assert not EmotionCatalog(r.folder, "other").list()
    assert "media_id" not in catalog.list()[0].public()
    for field in ("reviewed", "enabled", "media_id", "emotion_id"):
        assert not select(ctx, "casual_chat", [asset.model_copy(update={field: None})])[0]
    r.ws.simulator.reply_policy.reply_badge_enabled = False
    turn = engine.prepare(sim, [sim.make("哈哈")], "batch")
    engine.plan(turn, "好嘞")
    assert turn.plan.gif_only and engine.valid(turn)
    r.ws.simulator.reply_policy.reply_badge_enabled = True
    assert not engine.valid(turn)


async def test_no_reply_wins(runtime):
    r = runtime
    await r.update_reply_plugin(
        "gif_reply", {"enabled": True, "mode": "live", "options": {"probability": 1}}
    )
    r.router.generate = AsyncMock(return_value=AgentResponse(action="no_reply"))
    await r.scheduler.inbound(r.simulator.make("哈哈"), window=0.001)
    await asyncio.gather(*r.scheduler.tasks)
    assert not r.audit.counts()["outbound"]
    assert r.audit.actions.recent()[0]["reason"] == "NO_REPLY"


async def test_rate_limits_survive_new_engine(runtime):
    r = runtime
    config = {"enabled": True, "mode": "live", "options": {"probability": 1}}
    await r.update_reply_plugin("gif_reply", config)
    r.router.generate = AsyncMock(return_value=AgentResponse(reply_text="哈哈"))
    await r.scheduler.inbound(r.simulator.make("哈哈"), window=0.001)
    await asyncio.gather(*r.scheduler.tasks)
    r.scheduler.reload_plugins()

    def limit(room="demo-dm", resource="demo-cheer"):
        event = r.simulator.make("哈哈", conversation_id=room)
        ctx = r.scheduler.plugins.prepare(r.simulator, [event], "batch").ctx
        return r.audit.actions.limited(ctx, "gif_reply", resource)

    assert limit() == "COOLDOWN" and limit("other") == "DEDUP"
    assert not limit("other", "another")
    await r.update_reply_plugin("gif_reply", {"options": {"daily_cap": 1}})
    assert limit("other", "another") == "DAILY_CAP"
    with r.audit.connect(write=True) as db:
        db.execute("UPDATE outbound_actions SET created_at_ms=?", (now_ms() - 8 * 86_400_000,))
    assert not limit()


async def test_broken_catalog_keeps_original_reply(runtime):
    from twinforge.reply_plugins.gif_reply.plugin import GifReply

    r = runtime
    await r.update_reply_plugin("gif_reply", {"enabled": True, "mode": "live"})
    ctx = r.scheduler.plugins.prepare(r.simulator, [r.simulator.make("哈哈")], "one").ctx
    ctx.event.connector_id = "dingtalk"
    (r.folder / "reply_emotions.json").write_text("{")
    assert GifReply().catalog(ctx) == []
