import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from twinforge.agents import AgentResponse
from twinforge.config import Settings, Workspace
from twinforge.reply_plugins.registry import load

ROOT = "/api/reply-plugins"


def test_defaults_registry_and_scopes():
    cfg = Workspace().reply_plugins
    for key, entry in cfg:
        assert not entry.enabled and entry.mode == "shadow"
        assert entry.scopes["dingtalk"].external == "deny"
        assert load(key).manifest.config_schema is type(entry)
    assert cfg.material_forward.options.auto_actions == ["doc_link", "forward_message"]
    assert cfg.material_forward.scopes["dingtalk"].internal_group == "review"
    assert cfg.material_forward.options.history.backfill_days == 30
    options = cfg.gif_reply.options
    assert options.allow_gif_only and options.probability == 0.25 and options.max_media_actions == 1
    assert (options.cooldown_hours, options.daily_cap, options.dedup_days) == (6, 3, 7)
    with pytest.raises(ValueError):
        load("custom")


def test_config_merge_and_api(client):
    r = client.app.state.runtimes["default"]
    disk = Settings().load()
    disk.dingtalk.internal = True
    disk.reply_plugins.gif_reply.options.daily_cap = 1
    r.settings.save(disk)
    assert not client.get(ROOT).json()["material_forward"]["enabled"]
    config = (
        client.put(
            ROOT + "/material_forward",
            json={"enabled": True, "scopes": {"simulator": {"enabled": False}}},
        )
        .raise_for_status()
        .json()
    )
    assert config["enabled"] and not config["scopes"]["simulator"]["enabled"]
    assert config["scopes"]["dingtalk"]["internal_dm"] == "auto"
    assert r.settings.load().dingtalk.internal and not r.ws.dingtalk.internal
    assert r.settings.load().reply_plugins.gif_reply.options.daily_cap == 1
    client.patch(
        "/api/connectors/simulator/reply-policy", json={"silence_seconds": 8}
    ).raise_for_status()
    assert r.settings.load().reply_plugins.gif_reply.options.daily_cap == 1
    for patch in (
        {"mode": "unknown"},
        {"scopes": {"dingtalk": {"external": "auto"}}},
        {"options": {"allow_file_resend": True}},
    ):
        assert client.put(ROOT + "/material_forward", json=patch).status_code == 422
    assert client.delete(ROOT + "/material-index/clear").json() == {"cleared": 0}
    assert client.get(ROOT + "/material-index").json()["total"] == 0
    assert (
        client.post(
            ROOT + "/material-index/sync", json={"conversation_id": "demo", "opt_in": True}
        ).status_code
        == 400
    )
    assert not (r.folder / "sent_materials.db").exists()


def test_offline_preview_no_writes(client):
    r = client.app.state.runtimes["default"]
    resp = (
        client.post(ROOT + "/preview", json={"text": "把产品使用手册发我一下"})
        .raise_for_status()
        .json()
    )
    assert resp["decisions"][0]["delivery_kind"] == "forward_message"
    assert resp["decisions"][1]["reason"] == "MATERIAL_REQUEST"
    assert not client.get(ROOT + "/audit").json()
    assert not r.simulator.history and not r.scheduler.plugins
    assert "actions" not in vars(r.audit)
    assert (
        client.post(ROOT + "/preview", json={"text": "hello", "resource_ref": "bad"}).status_code == 422
    )


def test_emotion_api(client):
    path = ROOT + "/emotions"
    created = client.post(path, json={"name": "点头", "tags": ["认可"]}).raise_for_status().json()
    assert not created["bound"] and not created["reviewed"]
    uid = created["id"]
    assert client.put(path + "/" + uid, json={"reviewed": True}).json()["reviewed"]
    assert client.get(path).json()[0]["name"] == "点头"
    assert client.post(path, json={"name": "拒绝", "media_id": "../path"}).status_code == 422
    client.delete(path + "/" + uid).raise_for_status()
    assert client.get(path).json() == []


async def send(r, text, draft="好嘞", **kwargs):
    r.router.generate = AsyncMock(return_value=AgentResponse(reply_text=draft))
    event = r.simulator.make(text, **kwargs)
    result = await r.scheduler.inbound(event, window=0.001)
    assert result["status"] == "pending"
    await asyncio.gather(*r.scheduler.tasks)
    assert r.router.generate.await_count == 1
    assert r.router.generate.await_args.args[0].tool_policy == "none"
    return event


async def test_bypass_and_shadow(runtime):
    r = runtime
    await send(r, "产品方案发我一下")
    assert not r.scheduler.plugins and "actions" not in vars(r.audit)
    await r.update_reply_plugin("material_forward", {"enabled": True})
    await send(r, "把产品使用手册再发我一下", conversation_id="shadow-chat")
    assert r.simulator.history[-1]["text"].endswith("好嘞")
    assert not r.audit.rows("SELECT * FROM outbound_actions")
    records = r.audit.actions.recent()
    assert records[0]["mode"] == "shadow" and records[0]["decision"] == "auto_send"
    assert "产品" not in json.dumps(records, ensure_ascii=False)
    await r.update_reply_plugin("material_forward", {"enabled": False})
    assert r.scheduler.plugins is None


@pytest.mark.parametrize(
    "choice", ["approve", "reject", "expire", "revoke", "disable", "takeover", "recall"]
)
async def test_review_lifetime_and_recheck(runtime, choice, monkeypatch):
    r = runtime
    await r.update_reply_plugin("material_forward", {"enabled": True, "mode": "live"})
    await send(r, "产品使用手册再发我一下", conversation_type="group")
    engine = r.scheduler.plugins
    (review,) = engine.list_reviews()
    uid = review["id"]
    assert not r.audit.counts()["outbound"]
    if choice == "approve":
        assert await r.scheduler.approve_plugin(uid) == "SENT"
        assert r.simulator.history[-1]["media_action"] == "forward_message"
    elif choice == "reject":
        engine.take_review(uid, False)
    elif choice == "expire":
        monkeypatch.setattr(
            "twinforge.reply_plugins.engine.now_ms", lambda: review["expires_at_ms"] + 1
        )
    elif choice == "revoke":
        r.simulator.material_access = False
        assert await r.scheduler.approve_plugin(uid) == "CANCELLED"
    elif choice == "disable":
        await r.update_reply_plugin("material_forward", {"enabled": False})
    else:
        await r.ingest_event(
            r.simulator.make(
                "收到", conversation_type="group", action="reply" if choice == "takeover" else "recall"
            )
        )
    with pytest.raises(ValueError):
        await r.scheduler.approve_plugin(uid)
    assert r.audit.counts()["outbound"] == (choice == "approve")


async def test_simulator_dry_run_isolated_from_real_accounts(runtime):
    from twinforge.config import LiveKnowledgeSpace

    r = runtime
    r.ws.live_knowledge_spaces = [LiveKnowledgeSpace(name="Demo", workspace_url="space")]
    r.live_kb.search = AsyncMock(side_effect=AssertionError)
    await r.update_reply_plugin(
        "gif_reply", {"enabled": True, "mode": "dry_run", "options": {"probability": 1}}
    )
    await send(r, "哈哈", relation_tier="superior")
    assert r.audit.actions.recent()[0]["reason"] == "RELATION"
    await send(
        r, "哈哈", conversation_id="second", relation_tier="familiar_peer", media_outcome="FAILED"
    )
    assert r.audit.actions.recent()[0]["reason"] == "PARTIAL"
    r.live_kb.search.assert_not_awaited()
    assert r.audit.counts()["outbound"] == 2
