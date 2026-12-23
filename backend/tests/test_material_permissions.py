import json
from dataclasses import replace
from unittest.mock import AsyncMock, Mock

import pytest
from twinforge.config import LiveKnowledgeSpace, digest
from twinforge.reply_plugins.material_forward.history_index import sync_conversation
from twinforge.reply_plugins.material_forward.intent import detect_intent
from twinforge.reply_plugins.material_forward.ranking import rank
from twinforge.reply_plugins.policy import MaterialGrant, RecipientGrant, account_scope
from twinforge.storage import now_ms


@pytest.fixture
async def ding(runtime, monkeypatch):
    r = runtime
    monkeypatch.setenv("DING_OWNER_ID", "alice")
    cfg = r.ws.dingtalk
    cfg.enabled, cfg.internal, cfg.mode, cfg.cli_profile = True, True, "dws", "sample"
    conn = r.connectors.get("dingtalk")
    conn.connected = True
    await r.update_reply_plugin("material_forward", {"enabled": True, "mode": "live"})
    e = r.simulator.make("发我产品使用手册.pdf", sender_id="bob", conversation_id="demo")
    event = e.model_copy(
        update={"platform": "dingtalk", "connector_id": "dingtalk", "sender_open_id_verified": True}
    )
    grant = RecipientGrant(
        account_scope=account_scope(r.ws, r.audit),
        sender_hash=r.audit.hash("bob"),
        conversation_hash=r.audit.hash("demo"),
        zone="internal_dm",
        expires_at_ms=now_ms() + 60_000,
    )
    return r, conn, event, grant


def write_grant(r, grant):
    (r.folder / "reply_grants.json").write_text(json.dumps([grant.model_dump()]))


async def test_platform_internal_is_insufficient(ding):
    r, conn, event, grant = ding
    engine = r.scheduler.plugins
    assert not engine.prepare(conn, [event], "none").ctx.grant
    write_grant(r, grant)
    assert engine.prepare(conn, [event], "allowed").ctx.grant
    for changes in (
        {"sender_id": "other"},
        {"sender_open_id_verified": False},
        {"trust_zone": "external"},
        {"conversation_id": "other"},
        {"conversation_type": "group"},
    ):
        assert not engine.prepare(conn, [event.model_copy(update=changes)], "deny").ctx.grant
    r.ws.dingtalk.cli_profile = "different"
    assert not engine.prepare(conn, [event], "none").ctx.grant


async def test_global_search_requires_recipient_and_node_grants(ding):
    r, conn, event, grant = ding
    event.blocks[0].text = "星河云仓的方案发我下"
    title = "星河云仓科技方案"
    hit = {"source": "dws_doc", "title": title, "node_id": "sample-node"}
    conn.search_material_metadata = Mock(return_value=[hit])
    engine = r.scheduler.plugins
    turn = await engine.prepare_async(conn, [event], "no-grants")
    engine.plan(turn, "")
    assert turn.plan.audit.decision == "deny"
    conn.search_material_metadata.assert_not_called()
    write_grant(r, grant)
    turn = await engine.prepare_async(conn, [event], "no-node")
    engine.plan(turn, "")
    assert turn.plan.audit.decision == "fallback" and turn.plan.audit.filtered_count == 1
    grant.materials.append(
        MaterialGrant(
            source_hash=r.audit.hash(digest("dws", "sample-node", title)),
            kind="doc_link",
            target_id="sample-node",
            disclosure_scope="workspace_internal",
            reviewed=True,
            official=True,
        )
    )
    write_grant(r, grant)
    r.ws.live_knowledge_spaces = [LiveKnowledgeSpace(id="s", name="Demo", workspace_url="space")]
    turn = await engine.prepare_async(conn, [event], "allowed", live_items=[{**hit, "space_id": "s"}])
    engine.plan(turn, "")
    assert turn.plan.audit.decision == "auto_send" and turn.plan.audit.filtered_count == 1
    assert turn.plan.text.endswith("https://alidocs.dingtalk.com/i/nodes/sample-node")
    assert engine.valid(turn)
    conn.search_material_metadata.assert_called_with("星河云仓")
    assert conn.search_material_metadata.call_count == 2
    grant.materials.clear()
    write_grant(r, grant)
    assert not engine.valid(turn)


async def test_dws_sync_exact_grant_and_revocation(ding):
    r, conn, event, grant = ding
    engine = r.scheduler.plugins
    write_grant(r, grant)
    conn.sent_material_metadata = AsyncMock(
        return_value=[
            {
                "senderOpenDingTalkId": "alice",
                "conversationId": "demo",
                "messageId": "original",
                "msgType": "file",
                "fileName": "产品使用手册.pdf",
                "sentAtMs": now_ms(),
            }
        ]
    )
    assert await sync_conversation(r, "demo") == 1
    turn = engine.prepare(conn, [event], "one")
    engine.plan(turn, "draft")
    assert turn.plan.audit.decision == "fallback"
    grant.materials.append(
        MaterialGrant(
            source_hash=r.audit.hash(digest("history", "demo", "original")),
            kind="forward_message",
            target_id="original",
            disclosure_scope="workspace_internal",
            reviewed=True,
        )
    )
    write_grant(r, grant)
    turn = engine.prepare(conn, [event], "two")
    engine.plan(turn, "draft")
    assert turn.plan.audit.decision == "auto_send" and engine.valid(turn)
    grant.materials.clear()
    write_grant(r, grant)
    assert not engine.valid(turn)


async def test_structured_node_only_and_ec_never_a_delivery_source(ding):
    r, conn, event, grant = ding
    r.ws.live_knowledge_spaces = [LiveKnowledgeSpace(id="s", name="Demo", workspace_url="space")]
    node = {
        "space_id": "s",
        "title": "产品使用手册.pdf",
        "node_id": "guide",
        "extension": "pdf",
        "url": "https://example.invalid/untrusted",
    }
    grant.materials.append(
        MaterialGrant(
            source_hash=r.audit.hash(digest("live", "s", "guide", "")),
            kind="doc_link",
            target_id="guide",
            disclosure_scope="workspace_internal",
            reviewed=True,
            official=True,
        )
    )
    write_grant(r, grant)
    engine = r.scheduler.plugins
    turn = engine.prepare(conn, [event], "lead", ec_text=node["url"])
    engine.plan(turn, node["url"])
    assert turn.plan.audit.decision == "fallback" and node["url"] not in turn.plan.text
    turn = engine.prepare(conn, [event], "live", live_items=[node])
    engine.plan(turn, "draft")
    assert turn.plan.audit.decision == "auto_send" and turn.plan.text.endswith("/i/nodes/guide")
    r.ws.live_knowledge_spaces[0].disclosure_scope = "owner_only"
    assert not engine.valid(turn)


async def test_authorize_before_dedup(runtime):
    r = runtime
    await r.update_reply_plugin("material_forward", {"enabled": True})
    sim = r.simulator
    ctx = r.scheduler.plugins.prepare(sim, [sim.make("发我产品使用手册")], "batch").ctx
    item = sim.simulated_materials()[0]
    ranked, filtered = rank(
        ctx,
        detect_intent(ctx.text),
        [
            replace(item, disclosure_scope="owner_only"),
            replace(item, disclosure_scope=""),
            replace(item, title="人事资料"),
            replace(item, same_conversation=False),
            item,
            item,
        ],
    )
    assert filtered == 4 and len(ranked) == 1 and ranked[0][0] == 100


async def test_local_metadata_never_sends_a_path_and_rechecks_file(ding, tmp_path):
    from twinforge.knowledge import KnowledgeSource
    from twinforge.reply_plugins.material_forward.retrieval import local_catalog

    r, conn, event, grant = ding
    folder = tmp_path / "samples"
    folder.mkdir()
    doc = folder / "产品使用手册.pdf"
    doc.write_bytes(b"example binary payload")
    (folder / "Guide.md").write_text("Example")
    source = r.knowledge.register(
        KnowledgeSource(path=str(folder), disclosure_scope="workspace_internal")
    )
    r.knowledge.sync(source)
    assert not r.knowledge.search("payload")
    assert next(local_catalog(r.knowledge, "Guide", r.audit)).title == "Guide.md"
    (item,) = local_catalog(r.knowledge, "产品使用手册", r.audit)
    assert str(folder) not in repr(item)
    grant.materials.append(
        MaterialGrant(
            source_hash=item.source_hash,
            kind="doc_link",
            target_id="guide",
            disclosure_scope="workspace_internal",
            reviewed=True,
            official=True,
        )
    )
    write_grant(r, grant)
    engine = r.scheduler.plugins
    turn = engine.prepare(conn, [event], "local", knowledge=r.knowledge)
    engine.plan(turn, "draft")
    assert turn.plan.audit.decision == "auto_send" and engine.valid(turn)
    assert str(folder) not in turn.plan.text
    doc.write_bytes(b"revision")
    assert not engine.valid(turn)


@pytest.mark.parametrize("verified", [True, False])
async def test_real_connector_pipeline_mocked_single_live_lookup(ding, verified):
    import asyncio

    from twinforge.agents import AgentResponse
    from twinforge.connectors.base import DeliveryReceipt

    r, conn, event, grant = ding
    r.hosting.bind_connector("dingtalk", "mock", True)
    r.ws.live_knowledge_spaces = [LiveKnowledgeSpace(id="s", name="Demo", workspace_url="space")]
    r.live_kb.search = AsyncMock(
        return_value={
            "formatted_block": "excerpt",
            "items": [
                {"space_id": "s", "title": "产品使用手册.pdf", "node_id": "guide", "extension": "pdf"}
            ],
        }
    )
    if verified:
        grant.materials.append(
            MaterialGrant(
                source_hash=r.audit.hash(digest("live", "s", "guide", "")),
                kind="doc_link",
                target_id="guide",
                disclosure_scope="workspace_internal",
                reviewed=True,
                official=True,
            )
        )
        write_grant(r, grant)
    conn.inspect_takeover = AsyncMock(return_value=(None, []))
    conn.send_reply = AsyncMock(return_value=DeliveryReceipt(status="SENT"))
    r.router.generate = AsyncMock(
        return_value=AgentResponse(reply_text="https://example.invalid/untrusted")
    )
    assert (await r.scheduler.inbound(event, window=0.005))["status"] == "pending"
    await asyncio.gather(*r.scheduler.tasks)
    r.live_kb.search.assert_awaited_once()
    req = r.router.generate.await_args.args[0]
    assert req.tool_policy == "none" and any(b["text"] == "excerpt" for b in req.context_blocks)
    if verified:
        conn.send_reply.assert_awaited_once()
        text = conn.send_reply.await_args.args[0].text
        assert text.endswith("/i/nodes/guide") and "untrusted" not in text
    else:
        conn.send_reply.assert_not_awaited()
    audit = json.dumps(r.audit.actions.recent())
    assert all(value not in audit for value in ("alice", "bob", "example.invalid", "guide", "excerpt"))


async def test_ec_lead_can_only_trigger_review(ding):
    r, conn, event, grant = ding
    event.blocks[0].text = "那份文件再发我一下"
    r.ws.live_knowledge_spaces = [LiveKnowledgeSpace(id="s", name="Demo", workspace_url="space")]
    grant.materials.append(
        MaterialGrant(
            source_hash=r.audit.hash(digest("live", "s", "guide", "")),
            kind="doc_link",
            target_id="guide",
            disclosure_scope="workspace_internal",
            reviewed=True,
            official=True,
        )
    )
    write_grant(r, grant)
    engine = r.scheduler.plugins
    for block, decision in [("https://example.invalid/Guide.pdf", "fallback"), ("Guide.pdf", "review")]:
        turn = engine.prepare(
            conn,
            [event],
            "lead",
            ec_text=block,
            live_items=[{"node_id": "guide", "space_id": "s", "title": "Guide.pdf"}],
        )
        engine.plan(turn, "draft")
        assert turn.plan.audit.decision == decision


async def test_clear_invalidates_in_progress_sync(ding):
    r, conn, _, grant = ding
    write_grant(r, grant)

    async def clear_during_query(*_):
        r.scheduler.plugins.invalidate_history()
        return []

    conn.sent_material_metadata = clear_during_query
    with pytest.raises(ValueError):
        await sync_conversation(r, "demo")
    assert not (r.folder / "sent_materials.db").exists()


async def test_owner_grants_cannot_override_scope_or_expiry(ding):
    r, conn, event, grant = ding
    engine = r.scheduler.plugins
    grant.zone = "internal_group"
    event.conversation_type = "group"
    event.trust_zone = "internal_group"
    write_grant(r, grant)
    assert not engine.prepare(conn, [event], "batch").ctx.grant
    grant.members_verified = True
    write_grant(r, grant)
    assert engine.prepare(conn, [event], "batch").ctx.grant
    grant.expires_at_ms = 1
    write_grant(r, grant)
    assert not engine.prepare(conn, [event], "batch").ctx.grant
