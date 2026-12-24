import asyncio
import json
from dataclasses import replace
from unittest.mock import AsyncMock, Mock

import pytest
from twinforge.agents import AgentResponse
from twinforge.config import LiveKnowledgeSpace
from twinforge.connectors.base import DeliveryReceipt
from twinforge.reply_plugins.gif_reply.catalog import EmotionCatalog
from twinforge.reply_plugins.material_forward.history_index import search_history, sync_conversation
from twinforge.reply_plugins.material_forward.intent import detect_intent
from twinforge.reply_plugins.material_forward.ranking import rank
from twinforge.reply_plugins.material_forward.retrieval import authorize
from twinforge.reply_plugins.policy import MaterialGrant, RecipientGrant, account_scope
from twinforge.storage import now_ms


@pytest.fixture
async def ding(runtime, monkeypatch):
    r = runtime
    monkeypatch.setenv("DING_OWNER_ID", "demo-owner")
    cfg = r.ws.dingtalk
    cfg.enabled, cfg.internal, cfg.mode, cfg.cli_profile = True, True, "dws", "sample"
    conn = r.connectors.get("dingtalk")
    conn.connected = True
    conn.search_material_metadata = Mock(return_value=[])
    conn._run = AsyncMock(side_effect=AssertionError)
    await r.update_reply_plugin("material_forward", {"enabled": True, "mode": "live"})
    event = conn.parse_dws(
        {
            "senderOpenDingTalkId": "demo-guest",
            "conversationId": "demo",
            "messageId": "request",
            "text": "发我产品使用手册.pdf",
        }
    )
    assert not (r.folder / "reply_grants.json").exists()
    return r, conn, event


@pytest.fixture
def legacy_grants(ding, monkeypatch):
    r, _, event = ding
    entries = [
        RecipientGrant(
            account_scope=account_scope(r.ws, r.audit),
            sender_hash=r.audit.hash(event.sender_id),
            conversation_hash=r.audit.hash(event.conversation_id),
            zone="internal_dm",
            expires_at_ms=now_ms() + 60_000,
        )
    ]
    monkeypatch.setattr("twinforge.reply_plugins.policy.current_grants", lambda *_: entries)
    return entries


async def test_verified_recipient_follows_identity_and_trust_zone(ding):
    r, conn, event = ding
    engine = r.scheduler.plugins
    for changes in (
        {"sender_id": "unknown"},
        {"sender_open_id_verified": False},
        {"trust_zone": "external"},
        {"is_from_owner": True},
        {"is_bot": True},
        {"is_mention_all": True},
        {"conversation_type": "group", "is_mention_owner": True},
        {"conversation_type": "group", "trust_zone": "internal_group", "is_mention_owner": False},
    ):
        turn = await engine.prepare_async(conn, [event.model_copy(update=changes)], "deny")
        engine.plan(turn, "")
        assert turn.ctx.grant is None and turn.plan.audit.decision == "deny"
    conn.connected = False
    assert not engine.prepare(conn, [event], "offline").ctx.grant
    conn.connected, r.ws.dingtalk.internal = True, False
    assert not engine.prepare(conn, [event], "external").ctx.grant
    conn.search_material_metadata.assert_not_called()
    r.ws.dingtalk.internal = True
    grant = engine.prepare(conn, [event], "verified").ctx.grant
    assert grant.account_scope == account_scope(r.ws, r.audit)
    assert grant.zone == "internal_dm" and not grant.materials
    assert grant.sender_hash == r.audit.hash(event.sender_id)
    assert grant.conversation_hash == r.audit.hash(event.conversation_id)
    assert engine.prepare(conn, [event], "again").ctx.grant == grant
    r.ws.dingtalk.cli_profile = None
    assert not engine.prepare(conn, [event], "no-account").ctx.grant


async def test_verified_follow_up_cannot_authorize_an_unverified_request(ding):
    r, conn, request = ding
    engine = r.scheduler.plugins
    follow_up = request.model_copy(update={"message_id": "follow-up", "blocks": []})
    unverified = request.model_copy(update={"sender_open_id_verified": False})
    turn = engine.prepare(conn, [unverified, follow_up], "mixed")
    engine.plan(turn, "")
    assert not turn.ctx.grant and turn.plan.audit.reason == "SCOPE_DENIED"
    conn.search_material_metadata.assert_not_called()
    assert engine.prepare(conn, [request, follow_up], "verified").ctx.grant


@pytest.mark.parametrize("source", ["dws_doc", "dws_drive"])
async def test_global_search_without_grants(ding, source):
    r, conn, event = ding
    event.blocks[0].text = "星河云仓科技的方案发我下"
    hit = {"source": source, "title": "星河云仓科技方案", "node_id": "sample-node"}
    conn.search_material_metadata.return_value = [hit]
    engine = r.scheduler.plugins
    turn = await engine.prepare_async(conn, [event], "no-grants")
    engine.plan(turn, "")
    assert turn.plan.audit.decision == "auto_send" and engine.valid(turn)
    assert turn.plan.text.endswith("https://alidocs.dingtalk.com/i/nodes/sample-node")
    assert turn.plan.resource.approval.reviewed and not turn.plan.resource.approval.official
    conn.search_material_metadata.assert_called_once_with("星河云仓科技")
    for changes in (
        {"target_id": ""},
        {"target_id": "../node"},
        {"source": "local"},
        {"title": "星河云仓机密方案"},
        {"title": "星河/云仓方案"},
        {"disclosure_scope": "owner_only"},
    ):
        assert authorize(turn.ctx, replace(turn.plan.resource, **changes)) is None
    r.ws.dingtalk.cli_profile = "another"
    assert not engine.valid(turn)


async def test_missing_or_ambiguous_legacy_entries_do_not_block_search(ding, legacy_grants):
    r, conn, event = ding
    engine = r.scheduler.plugins
    hit = {"source": "dws_doc", "title": "产品使用手册.pdf", "node_id": "guide"}
    conn.search_material_metadata.return_value = [hit]
    r.ws.live_knowledge_spaces = [LiveKnowledgeSpace(id="s", name="Demo", workspace_url="space")]
    (empty,) = legacy_grants
    other = empty.model_copy(update={"sender_hash": r.audit.hash("other")})
    for entries in ([empty], [other], [empty, empty], []):
        legacy_grants[:] = entries
        turn = engine.prepare(conn, [event], "legacy", live_items=[{**hit, "space_id": "s"}])
        engine.plan(turn, "")
        assert not turn.ctx.grant.materials
        assert turn.plan.audit.decision == "auto_send" and engine.valid(turn)
        assert turn.plan.audit.candidate_count == 2 and turn.plan.audit.eligible_count == 1


@pytest.fixture
async def synced(ding):
    r, conn, event = ding
    conn.sent_material_metadata = AsyncMock(
        return_value=[
            {
                "senderOpenDingTalkId": "demo-owner",
                "conversationId": "demo",
                "messageId": "original",
                "msgType": "file",
                "fileName": "产品使用手册.pdf",
                "sentAtMs": now_ms(),
            }
        ]
    )
    assert await sync_conversation(r, "demo") == 1
    return r, conn, event


async def test_dws_sync_and_forward_without_grants(synced):
    r, conn, event = synced
    account = account_scope(r.ws, r.audit)
    (row,) = search_history(r.audit, account, 30, "产品使用", "demo")
    assert row["target_id"] == "original"
    r.hosting.bind_connector("dingtalk", "mock", True)
    r.router.generate = AsyncMock(return_value=AgentResponse(reply_text="示例草稿"))
    conn.inspect_takeover = AsyncMock(return_value=(None, []))
    conn.send_reply = AsyncMock(return_value=DeliveryReceipt(status="SENT"))
    conn.send_action = AsyncMock(return_value=DeliveryReceipt(status="SENT"))
    assert (await r.scheduler.inbound(event, window=0.001))["status"] == "pending"
    await asyncio.gather(*r.scheduler.tasks)
    conn.send_action.assert_awaited_once()
    action = conn.send_action.await_args.args[0]
    assert action.kind == "forward_message" and action.event.conversation_id == "demo"
    assert action.resolve("dingtalk", r.ws.workspace_id) == ("original", "")
    assert "original" not in str(r.audit.actions.recent())


async def test_history_requires_same_conversation_owner_target_and_no_recall(synced):
    r, conn, event = synced
    engine = r.scheduler.plugins
    turn = engine.prepare(conn, [event], "one")
    engine.plan(turn, "draft")
    assert turn.plan.audit.decision == "auto_send" and engine.valid(turn)
    for changes in (
        {"owner_sent": False},
        {"same_conversation": False},
        {"target_id": ""},
        {"target_id": "other"},
        {"target_id": "--invalid"},
    ):
        assert authorize(turn.ctx, replace(turn.plan.resource, **changes)) is None
    recall = event.model_copy(update={"message_id": "original", "event_kind": "message_recalled"})
    conn.observe(recall)
    assert not engine.valid(turn)
    conn.signals.clear()
    assert engine.valid(turn)
    assert r.audit.inbound(recall)
    assert not engine.valid(turn)


async def test_structured_node_only_and_ec_never_a_delivery_source(ding):
    r, conn, event = ding
    r.ws.live_knowledge_spaces = [LiveKnowledgeSpace(id="s", name="Demo", workspace_url="space")]
    node = {
        "space_id": "s",
        "title": "产品使用手册.pdf",
        "node_id": "guide",
        "extension": "pdf",
        "url": "https://example.invalid/untrusted",
    }
    engine = r.scheduler.plugins
    turn = engine.prepare(conn, [event], "lead", ec_text=node["url"])
    engine.plan(turn, node["url"])
    assert turn.plan.audit.decision == "fallback" and node["url"] not in turn.plan.text
    turn = engine.prepare(conn, [event], "live", live_items=[node])
    engine.plan(turn, "draft")
    assert turn.plan.audit.decision == "auto_send" and turn.plan.text.endswith("/i/nodes/guide")
    assert not turn.plan.resource.approval.official and engine.valid(turn)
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


async def test_local_metadata_never_sends_a_path_and_rechecks_file(ding, legacy_grants, tmp_path):
    from twinforge.knowledge import KnowledgeSource
    from twinforge.reply_plugins.material_forward.retrieval import local_catalog

    r, conn, event = ding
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
    engine = r.scheduler.plugins
    turn = engine.prepare(conn, [event], "unmapped", knowledge=r.knowledge)
    engine.plan(turn, "draft")
    assert turn.plan.audit.decision == "fallback"
    legacy_grants[0].materials.append(
        MaterialGrant(
            source_hash=item.source_hash,
            kind="doc_link",
            target_id="guide",
            disclosure_scope="workspace_internal",
            reviewed=True,
            official=True,
        )
    )
    turn = engine.prepare(conn, [event], "local", knowledge=r.knowledge)
    engine.plan(turn, "draft")
    assert turn.plan.audit.decision == "auto_send" and engine.valid(turn)
    assert str(folder) not in turn.plan.text and turn.plan.text.endswith("/i/nodes/guide")
    doc.write_bytes(b"revision")
    assert not engine.valid(turn)


@pytest.mark.parametrize("verified", [True, False])
async def test_real_connector_pipeline_mocked_single_live_lookup(ding, verified):
    r, conn, event = ding
    event.sender_open_id_verified = verified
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
    assert all(
        v not in audit for v in ("demo-owner", "demo-guest", "example.invalid", "guide", "excerpt")
    )


async def test_ec_lead_can_only_trigger_review(ding):
    r, conn, event = ding
    event.blocks[0].text = "那份文件再发我一下"
    r.ws.live_knowledge_spaces = [LiveKnowledgeSpace(id="s", name="Demo", workspace_url="space")]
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
    r, conn, _ = ding

    async def clear_during_query(*_):
        r.scheduler.plugins.invalidate_history()
        return []

    conn.sent_material_metadata = clear_during_query
    with pytest.raises(ValueError, match="账号或权限发生变化"):
        await sync_conversation(r, "demo")
    assert not (r.folder / "sent_materials.db").exists()


async def test_sync_respects_scope_and_conversation_lists(ding):
    r, conn, _ = ding
    conn.sent_material_metadata = AsyncMock(return_value=[])
    scope = r.ws.reply_plugins.material_forward.scopes["dingtalk"]
    policy = r.ws.orchestration
    scope.internal_dm = "deny"
    policy.allowed_conversation_hashes = [r.audit.hash("demo")]
    policy.blocked_conversation_hashes = [r.audit.hash("demo")]
    with pytest.raises(ValueError):
        await sync_conversation(r, "demo")
    policy.blocked_conversation_hashes.clear()
    with pytest.raises(ValueError):
        await sync_conversation(r, "other")
    scope.enabled = False
    with pytest.raises(ValueError):
        await sync_conversation(r, "demo")
    scope.enabled, scope.internal_group = True, "deny"
    with pytest.raises(ValueError):
        await sync_conversation(r, "demo")
    conn.sent_material_metadata.assert_not_awaited()
    scope.internal_group = "review"
    assert await sync_conversation(r, "demo") == 0
    conn.sent_material_metadata.assert_awaited_once()


@pytest.mark.parametrize("zone", ["internal_dm", "internal_group"])
async def test_scope_review_and_deny_apply_to_verified_recipients(ding, zone):
    r, conn, event = ding
    if zone == "internal_group":
        event.conversation_type, event.trust_zone, event.is_mention_owner = "group", zone, True
    else:
        await r.update_reply_plugin("material_forward", {"scopes": {"dingtalk": {zone: "review"}}})
    conn.search_material_metadata.return_value = [
        {"source": "dws_doc", "title": "产品使用手册.pdf", "node_id": "guide"}
    ]
    engine = r.scheduler.plugins
    turn = engine.prepare(conn, [event], "review")
    engine.plan(turn, "")
    assert turn.ctx.grant.members_verified == (zone == "internal_group")
    assert turn.plan.audit.top_score >= 85 and turn.plan.audit.decision == "review"
    assert engine.valid(turn)
    await r.update_reply_plugin("material_forward", {"scopes": {"dingtalk": {zone: "deny"}}})
    assert not engine.valid(turn)
    engine = r.scheduler.plugins
    turn = engine.prepare(conn, [event], "denied")
    engine.plan(turn, "")
    assert turn.plan.audit.reason == "SCOPE_DENIED"
    conn.search_material_metadata.assert_called_once()


async def test_familiar_gif_uses_console_scope_without_grants(ding):
    r, conn, event = ding
    event.blocks[0].text = "哈哈"
    await r.update_reply_plugin(
        "gif_reply", {"enabled": True, "mode": "live", "options": {"probability": 1}}
    )
    catalog = EmotionCatalog(r.folder, account_scope(r.ws, r.audit))
    catalog.save(r.simulator.simulated_emotions()[0].model_dump())
    engine = r.scheduler.plugins
    turn = engine.prepare(conn, [event], "gif", relation="familiar_peer")
    engine.plan(turn, "好嘞")
    assert turn.plan.audit.delivery_kind == "emotion" and engine.valid(turn)
    await r.update_reply_plugin("gif_reply", {"scopes": {"dingtalk": {"internal_dm": "deny"}}})
    engine = r.scheduler.plugins
    turn = engine.prepare(conn, [event], "disabled", relation="familiar_peer")
    assert engine.plan(turn, "好嘞")[-1]["reason"] == "SCOPE_DENIED" and not turn.plan
