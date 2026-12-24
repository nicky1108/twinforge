import asyncio
import json
from dataclasses import replace
from unittest.mock import AsyncMock, Mock

import pytest
from twinforge.agents import AgentResponse
from twinforge.config import LiveKnowledgeSpace, Workspace
from twinforge.connectors.base import DeliveryReceipt
from twinforge.knowledge.live_space import LiveKnowledgeService
from twinforge.reply_plugins.material_forward.intent import detect_intent
from twinforge.reply_plugins.material_forward.plugin import FALLBACK
from twinforge.storage import now_ms


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("把产品方案转给 Bob", "OTHER_RECIPIENT"),
        ("把文件发给另一个群", "OTHER_RECIPIENT"),
        ("导出所有文件", "BULK"),
        ("把所有资料打包发我", "BULK"),
        ("薪资文件发我", "SENSITIVE"),
        ("把人事资料发我", "SENSITIVE"),
    ],
)
def test_rejections(text, reason):
    assert detect_intent(text).denied == reason


def test_slots_and_addressing():
    assert detect_intent("这份手册写得很清晰") is None
    intent = detect_intent("上次那份产品使用手册 V2 PDF 版再发我一下")
    assert intent.topic == "产品使用" and intent.material_type == "手册" and intent.version == "V2"
    assert intent.format == "pdf" and intent.history_hint
    assert detect_intent("文件发我", group=True, addressed=False).denied == "NOT_DIRECTED"


@pytest.mark.parametrize(
    "kind",
    [
        "方案",
        "报告",
        "手册",
        "演示稿",
        "表格",
        "文档",
        "材料",
        "资料",
        "文件",
        "说明书",
        "原件",
        "链接",
        "下载地址",
        "PDF",
        "ppt",
        "PPTX",
        "XLS",
        "xlsx",
        "Doc",
        "DOCX",
        "document",
        "File",
        "LINK",
    ],
)
def test_core_topic_and_kind(kind):
    intent = detect_intent(f"星河云仓的{kind}发我下")
    assert intent.topic == "星河云仓" and intent.material_type == kind
    if kind == "document":
        assert not intent.format


async def test_live_prefetch_single_search():
    live = LiveKnowledgeService(Workspace())
    items = [{"title": "Guide", "node_id": "guide"}]
    live.search = AsyncMock(return_value={"formatted_block": "context", "items": items})
    assert await live.prefetch("Guide", "internal_dm", include_items=True) == ("context", items)
    live.search.assert_awaited_once()


@pytest.mark.parametrize(
    ("text", "expected", "kind"),
    [
        ("发我产品介绍链接", "auto_send", "doc_link"),
        ("发我产品使用手册.pdf", "auto_send", "forward_message"),
        ("产品方案发我一下", "auto_send", ""),
        ("把使用手册发我", "review", "forward_message"),
        ("把方案发我", "fallback", ""),
        ("星河云仓的方案发我下", "fallback", ""),
        ("发我不存在的文档", "fallback", ""),
        ("把产品方案发给 Bob", "deny", ""),
    ],
)
async def test_material_decisions(runtime, text, expected, kind):
    r = runtime
    await r.update_reply_plugin("material_forward", {"enabled": True, "mode": "live"})
    engine = r.scheduler.plugins
    turn = engine.prepare(r.simulator, [r.simulator.make(text)], "batch")
    engine.plan(turn, "https://example.invalid/draft")
    plan = turn.plan
    assert plan.audit.decision == expected and plan.audit.delivery_kind == kind
    assert "draft" not in plan.text
    if expected == "fallback":
        assert plan.text == FALLBACK
    if expected == "review":
        assert plan.audit.reason == "CONFIRM_REQUIRED"
    if expected == "auto_send" and kind:
        assert plan.audit.reason == "AUTHORIZED_MATCH"
        assert plan.audit.top_score >= 85 and plan.audit.filtered_count > 0
    if expected == "auto_send" and not kind:
        assert plan.audit.reason == "CHOICE_OFFERED" and plan.resource is None
        assert "1. 《产品方案》（v1）\n2. 《产品方案》（v2）" in plan.text
        assert "https" not in plan.text and engine.valid(turn)


@pytest.fixture
async def material(runtime):
    await runtime.update_reply_plugin("material_forward", {"enabled": True, "mode": "live"})
    runtime.router.generate = AsyncMock(return_value=AgentResponse(reply_text="示例草稿"))
    runtime.simulator.search_material_metadata = Mock(return_value=[])
    return runtime


async def receive(r, text, **kwargs):
    event = r.simulator.make(text, **kwargs)
    result = await r.scheduler.inbound(event, window=0.001)
    assert result["status"] == "pending"
    await asyncio.gather(*r.scheduler.tasks)
    return event


@pytest.mark.parametrize("chat", ["dm", "group"])
async def test_numbered_offer_then_only_first_document(material, chat):
    r = material
    await receive(r, "产品方案发我", conversation_type=chat)
    assert r.simulator.capabilities().supports_interactive_card
    assert r.scheduler.plugins.list_reviews() == []
    offer = r.simulator.history[-1]
    assert offer["role"] == "assistant" and "请回复序号选择" in offer["text"]
    first, second = offer["choices"][:2]
    assert first == {"id": first["id"], "index": 1, "title": "产品方案", "version": "v1"}
    assert second["id"] != first["id"] and second["index"] == 2 and second["version"] == "v2"
    assert "demo-one" not in str(offer) and "demo-two" not in str(offer)
    assert r.audit.rows("SELECT kind,resource_hash FROM outbound_actions") == [
        {"kind": "text", "resource_hash": None}
    ]
    await receive(r, " 1 ", conversation_type=chat)
    if chat == "group":
        (review,) = r.scheduler.plugins.list_reviews()
        assert review["version"] == "v1" and r.audit.counts()["outbound"] == 1
        assert await r.scheduler.approve_plugin(review["id"]) == "SENT"
    assert r.simulator.history[-1]["text"].endswith("/i/nodes/demo-one")
    assert r.audit.rows("SELECT kind,resource_hash FROM outbound_actions ORDER BY rowid") == [
        {"kind": "text", "resource_hash": None},
        {"kind": "doc_link", "resource_hash": r.audit.hash("v1")},
    ]
    assert not r.scheduler.plugins.list_reviews()
    logs = r.audit.actions.recent()
    assert [row["reason"] for row in logs if row["decision"] in ("auto_send", "review")] == [
        "CONFIRM_REQUIRED" if chat == "group" else "CHOICE_SELECTED",
        "CHOICE_OFFERED",
    ]
    assert all(s not in str(logs) for s in (first["title"], first["id"], "demo-one"))
    r.router.generate.assert_awaited_once()
    r.simulator.search_material_metadata.assert_called_once()
    await receive(r, "1", conversation_type=chat)
    assert r.simulator.history[-1]["text"].endswith("示例草稿")
    assert r.audit.actions.recent()[0]["reason"] == "NO_REQUEST"


async def test_choice_forwards_only_selected_original(material):
    r = material
    manual = r.simulator.simulated_materials()[0]
    other = replace(
        manual, title="产品使用手册 v2.pdf", source_hash="other", target_id="other-file", version="v2"
    )
    r.simulator.simulated_materials = Mock(return_value=[manual, other])
    r.simulator.send_action = AsyncMock(wraps=r.simulator.send_action)
    await receive(r, "把产品使用手册发我")
    r.simulator.send_action.assert_not_awaited()
    await receive(r, "2")
    r.simulator.send_action.assert_awaited_once()
    action = r.simulator.send_action.await_args.args[0]
    assert action.resolve("simulator", r.ws.workspace_id) == ("other-file", "")
    assert r.simulator.history[-2]["text"].endswith("我转一下原文件。")
    assert r.simulator.history[-1]["media_action"] == "forward_message"
    assert r.simulator.history[-1]["media_title"] == other.title


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("recipient", "SCOPE_DENIED"),
        ("material", "MATERIAL_DENIED"),
        ("cap", "DAILY_CAP"),
    ],
)
async def test_recheck_before_selection_delivery(material, change, reason):
    r = material
    await receive(r, "产品方案发我")
    if change == "recipient":
        r.simulator.recipient_verified = False
    elif change == "material":
        r.simulator.material_access = False
    else:
        r.audit.actions.limited = Mock(return_value="DAILY_CAP")
    await receive(r, "1")
    assert r.audit.counts()["outbound"] == 1
    assert r.audit.actions.recent()[1]["reason"] == reason
    assert not r.scheduler.plugins.choices.match(r.simulator.make("1"))
    assert not r.scheduler.plugins.list_reviews()


async def test_choice_scoped_to_requester_and_expires(material, monkeypatch):
    r = material
    await receive(r, "产品方案发我")
    for text, options in (
        ("1", {"conversation_id": "elsewhere"}),
        ("1", {"sender_id": "other"}),
        ("1", {"conversation_type": "group"}),
        ("9", {}),
        ("01", {}),
        ("第1份", {}),
    ):
        await receive(r, text, **options)
        assert r.simulator.history[-1]["text"].endswith("示例草稿")
    assert r.scheduler.plugins.choices.match(r.simulator.make("1"))
    later = now_ms() + 301_000
    monkeypatch.setattr("twinforge.reply_plugins.material_forward.choice_session.now_ms", lambda: later)
    await receive(r, "1")
    assert r.simulator.history[-1]["text"].endswith("示例草稿")
    assert not r.scheduler.plugins.choices.match(r.simulator.make("1"))


@pytest.mark.parametrize("status", ["DELIVERY_UNKNOWN", "FAILED"])
async def test_failed_offer_never_opens_choices(material, status):
    r = material
    r.simulator.send_reply = AsyncMock(return_value=DeliveryReceipt(status=status))
    await receive(r, "产品方案发我")
    assert not r.scheduler.plugins.choices.match(r.simulator.make("1"))


@pytest.mark.parametrize("cancel", ["takeover", "clear", "recall", "reload"])
async def test_pending_choice_cancelled(material, cancel):
    r = material
    event = await receive(r, "产品方案发我")
    assert r.scheduler.plugins.choices.match(r.simulator.make("2"))
    if cancel == "takeover":
        await r.ingest_event(r.simulator.make("我来处理", action="reply"))
    elif cancel == "clear":
        r.clear_simulator_history(event.conversation_id)
    elif cancel == "reload":
        r.scheduler.reload_plugins()
    else:
        await r.ingest_event(r.simulator.make(action="recall", message_id=event.message_id))
    assert not r.scheduler.plugins.choices.match(r.simulator.make("2"))


async def test_choices_ranked_capped_and_selected_from_metadata(material):
    r = material
    hits = [
        {"source": "dws_doc", "title": f"星河云仓科技分享{i}", "node_id": f"share-{i}"}
        for i in range(6)
    ]
    hits.append({"source": "dws_drive", "title": "星河云仓科技方案", "node_id": "top"})
    r.simulator.search_material_metadata.return_value = hits
    await receive(r, "星河云仓的方案发我下")
    choices = r.simulator.history[-1]["choices"]
    assert [row["title"] for row in choices] == [hits[-1]["title"]] + [h["title"] for h in hits[:4]]
    await receive(r, "2")
    r.simulator.search_material_metadata.assert_called_once()
    assert r.simulator.history[-1]["text"].endswith("/i/nodes/share-0")


@pytest.mark.parametrize("disable", [False, True])
async def test_live_selection_rechecks_space(material, disable):
    r = material
    space = LiveKnowledgeSpace(
        id="demo", name="Demo", workspace_url="space", disclosure_scope="workspace_internal"
    )
    r.ws.live_knowledge_spaces = [space]
    r.live_kb.search = AsyncMock(
        return_value={
            "items": [
                {
                    "title": f"星河云仓科技方案{i}",
                    "space_id": "demo",
                    "node_id": f"sample-{i}",
                    "version": "v2",
                }
                for i in (1, 2)
            ]
        }
    )
    await receive(r, "星河云仓的方案发我下")
    assert r.simulator.history[-1]["choices"][0]["version"] == "v2"
    if disable:
        space.enabled = False
    await receive(r, "1")
    if disable:
        assert r.audit.counts()["outbound"] == 1
    else:
        assert r.simulator.history[-1]["text"].endswith("/i/nodes/sample-1")
    r.live_kb.search.assert_awaited_once()


def test_simulator_click_api_and_old_buttons(client):
    r = client.app.state.runtimes["default"]
    client.put(
        "/api/reply-plugins/material_forward", json={"enabled": True, "mode": "dry_run"}
    ).raise_for_status()
    r.simulator.search_material_metadata = Mock(return_value=[])

    async def wait_for_reply():
        await asyncio.gather(*r.scheduler.tasks)

    def inbound(text, **extra):
        result = (
            client.post("/api/simulator/inbound", json={"text": text, "silence_sec": 1, **extra})
            .raise_for_status()
            .json()
        )
        if result["status"] == "pending":
            client.portal.call(wait_for_reply)
        return result

    assert inbound("产品方案发我")["status"] == "pending"
    page = client.get("/api/simulator/history").json()
    option = page["items"][-1]["choices"][1]
    assert option["id"] in page["active_choices"]
    assert inbound("1", choice_id=option["id"])["status"] == "skipped"
    assert inbound("2", choice_id=option["id"])["status"] == "pending"
    page = client.get("/api/simulator/history").json()
    assert not page["active_choices"]
    assert page["items"][-1]["text"].endswith("/i/nodes/demo-two")
    assert page["items"][-2]["plugin_decisions"][0]["reason"] == "CHOICE_SELECTED"
    assert inbound("2", choice_id=option["id"])["status"] == "skipped"
    assert not client.get("/api/reply-plugins/reviews").json()
    assert r.audit.counts()["outbound"] == 2


@pytest.mark.parametrize(
    "mode", ["number", "card_index", "card_target", "uid", "group", "disconnect", "disable_links"]
)
async def test_dingtalk_choice_offer_and_reauthorization(material, monkeypatch, mode):
    r = material
    monkeypatch.setenv("DING_OWNER_ID", "demo-owner")
    config = r.ws.dingtalk
    config.enabled, config.internal, config.mode, config.cli_profile = True, True, "dws", "sample"
    r.hosting.bind_connector("dingtalk", "mock", True)
    conn = r.connectors.get("dingtalk")
    conn.connected = True
    conn.inspect_takeover = AsyncMock(return_value=(None, []))
    sent = {"deliveryStatus": "delivered", "openMessageId": "card"}
    conn._run = AsyncMock(return_value=sent)
    if mode == "number":
        conn._run.side_effect = [RuntimeError(), sent, sent]
    conn.send_reply = AsyncMock(wraps=conn.send_reply)
    conn.send_action = AsyncMock(side_effect=AssertionError)
    docs = [
        {"source": "dws_doc", "node_id": "guide", "title": "星河云仓科技方案"},
        {"source": "dws_drive", "node_id": "training", "title": "星河云仓科技实训营分享"},
    ]
    conn.search_material_metadata = Mock(return_value=docs)
    assert not (r.folder / "reply_grants.json").exists()

    async def inbound(mid, **fields):
        event = conn.parse_dws(
            {
                "sender_open_dingtalk_id": "demo-guest",
                "conversationId": "demo",
                "conversationType": "group" if mode == "group" else "dm",
                "is_mention_owner": mode == "group",
                "messageId": mid,
                **fields,
            }
        )
        result = await r.scheduler.inbound(event, window=0.001)
        await asyncio.gather(*r.scheduler.tasks)
        return result

    request = "星河云仓的方案发我下"
    await inbound("unverified", text=request, sender_open_dingtalk_id="", senderId="demo-guest")
    conn.send_reply.assert_not_awaited()
    conn.search_material_metadata.assert_not_called()
    assert r.audit.actions.recent()[1]["reason"] == "SCOPE_DENIED"
    await inbound("request", text=request)
    conn.send_reply.assert_awaited_once()
    offer = conn.send_reply.await_args.args[0]
    assert len(offer.choices) == 2 and conn.capabilities().supports_interactive_card
    args = conn._run.await_args_list[0].args
    [wire] = json.loads(args[args.index("--a2ui-messages") + 1])
    buttons = [c for c in json.loads(wire)["createSurface"]["components"] if c["component"] == "Button"]
    action = buttons[1]["action"]["event"]
    assert action["context"]["choice_id"] == offer.choices[1].id
    assert "1. 《星河云仓科技方案》\n2. 《星河云仓科技实训营分享》" in offer.text
    assert "https" not in offer.text and not r.scheduler.plugins.list_reviews()
    assert r.audit.actions.recent()[1]["reason"] == "CHOICE_OFFERED"
    assert (await inbound("other", text="普通消息"))["reason"] == "COOLDOWN"
    assert (
        await inbound("invalid", type="card_action", action={"name": "other", "context": {"index": 1}})
    )["status"] == "skipped"
    if mode == "disconnect":
        conn.connected = False
    elif mode == "disable_links":
        conn.capabilities = Mock(
            return_value=conn.capabilities().model_copy(update={"supports_doc_link": False})
        )
    selection = None
    if mode == "card_target":
        selection = {
            "type": "card_action",
            "actionName": "material_choice",
            "actionContext": '{"targetId":"training"}',
        }
    elif mode == "card_index":
        selection = {
            "type": "card_action",
            "action": {"event": {"name": "material_choice", "context": {"choiceIndex": 2}}},
        }
    elif mode == "number":
        assert conn._run.await_args.args[0] == "+messages-reply"
        selection = {"text": "2"}
    else:
        event = conn.parse_dws(
            {
                "type": "user_card_action_triggered",
                "event_id": "demo-click",
                "timestamp": now_ms(),
                "payload": {
                    "body": {
                        "actionData": action,
                        "messageId": "card" if mode == "group" else "",
                        "conversationContextDTO": {"cid": "demo"},
                        "operatorDTO": {"uid": 10002},
                        "spaceType": "im_group" if mode == "group" else "im_single",
                    }
                },
            }
        )
        assert event.sender_id == "10002" and not event.sender_open_id_verified
        sessions = r.scheduler.plugins.choices
        assert sessions.match(event).option == offer.choices[1]
        if mode == "uid":
            key, pending = next(iter(sessions.pending.items()))
            duplicate = (*key[:2], "another-guest", *key[3:])
            sessions.pending[duplicate] = pending
            assert sessions.match(event) is None
            sessions.pending.pop(duplicate)
        for changes in (
            {"conversation_id": "another"},
            {"action_context": {"choiceIndex": 2}},
            {"action_context": {"choice_id": "stale", "choiceIndex": 2}},
            {"sender_open_id_verified": True, "sender_id": "other-guest"},
        ):
            assert sessions.match(event.model_copy(update=changes)) is None
        assert (await r.scheduler.inbound(event, window=0.001))["status"] == "pending"
        await asyncio.gather(*r.scheduler.tasks)
        assert not sessions.match(event)
        assert (await r.scheduler.inbound(event))["status"] == "duplicate"
        assert event.sender_id == "10002" and not event.sender_open_id_verified
    if selection:
        assert (await inbound("choice", **selection))["status"] == "pending"
    if mode in ("disconnect", "disable_links"):
        conn.send_reply.assert_awaited_once()
        expected = "SCOPE_DENIED" if mode == "disconnect" else "MATERIAL_DENIED"
        assert r.audit.actions.recent()[1]["reason"] == expected
    else:
        if mode == "group":
            conn.send_reply.assert_awaited_once()
            (review,) = r.scheduler.plugins.list_reviews()
            assert review["title"] == docs[1]["title"] and review["decision"] == "review"
            assert await r.scheduler.approve_plugin(review["id"]) == "SENT"
        else:
            assert r.audit.actions.recent()[1]["reason"] == "CHOICE_SELECTED"
        assert conn.send_reply.await_count == 2
        assert conn.send_reply.await_args.args[0].text.endswith("/i/nodes/training")
        if mode in ("uid", "group"):
            assert conn._run.await_count == 2
            target = ("--chat-id", "demo") if mode == "group" else ("--open-dingtalk-id", "demo-guest")
            assert conn._run.await_args.args[3:5] == target
            assert "--message-id" not in conn._run.await_args.args
    assert not r.scheduler.plugins.list_reviews()
    conn.search_material_metadata.assert_called_once()
    conn.send_action.assert_not_awaited()


async def test_old_and_concurrent_clicks_cannot_change_selection(material):
    r = material
    await receive(r, "产品方案发我")
    previous = r.simulator.history[-1]["choices"][0]
    await receive(r, "产品方案发我")
    options = r.simulator.history[-1]["choices"]
    old = r.simulator.make("1", choice_id=previous["id"])
    assert (await r.scheduler.inbound(old))["status"] == "skipped"
    first = r.simulator.make("1", choice_id=options[0]["id"])
    second = r.simulator.make("2", choice_id=options[1]["id"])
    assert (await r.scheduler.inbound(first, window=0.001))["status"] == "pending"
    assert (await r.scheduler.inbound(second, window=0.001))["reason"] == "IN_FLIGHT"
    await asyncio.gather(*r.scheduler.tasks)
    assert r.simulator.history[-1]["text"].endswith("/i/nodes/demo-one")
    assert r.audit.rows("SELECT kind FROM outbound_actions WHERE kind <> 'text'") == [
        {"kind": "doc_link"}
    ]


async def test_card_actions_are_bound_to_one_option(material):
    r = material
    await receive(r, "产品方案发我")
    choices = r.scheduler.plugins.choices
    for data in (
        {},
        {"index": "bad"},
        {"index": 1, "choiceIndex": 2},
        {"index": 2, "target": "demo-one"},
    ):
        event = r.simulator.make().model_copy(
            update={
                "event_kind": "card_action",
                "action_name": "material_choice",
                "action_context": data,
            }
        )
        assert not choices.match(event)
    assert choices.match(r.simulator.make("1"))


@pytest.mark.parametrize(
    ("settings", "ec_text"),
    [
        ({"scopes": {"simulator": {"internal_dm": "review"}}}, ""),
        ({"options": {"auto_actions": []}}, ""),
        ({"options": {"min_auto_score": 100}}, ""),
        ({}, "产品介绍.pdf"),
    ],
)
async def test_other_confirmation_reasons_still_review(material, settings, ec_text):
    r = material
    await r.update_reply_plugin("material_forward", settings)
    engine = r.scheduler.plugins
    text = "那份文件再发我一下" if ec_text else "发我产品介绍链接"
    turn = engine.prepare(r.simulator, [r.simulator.make(text)], "single", ec_text=ec_text)
    engine.plan(turn, "")
    assert turn.plan.audit.decision == "review" and turn.plan.audit.reason == "CONFIRM_REQUIRED"
    assert turn.plan.audit.ec_lead == bool(ec_text)


async def test_shadow_and_preview_do_not_create_sessions(material):
    r = material
    await r.update_reply_plugin("material_forward", {"mode": "shadow"})
    await receive(r, "产品方案发我")
    engine = r.scheduler.plugins
    assert r.simulator.history[-1]["text"].endswith("示例草稿")
    assert not engine.choices.match(r.simulator.make("1"))
    turn = engine.prepare(r.simulator, [r.simulator.make("产品方案发我")], "preview", preview=True)
    assert engine.plan(turn, "")[0]["reason"] == "CHOICE_OFFERED"
    assert not engine.choices.match(r.simulator.make("1"))
