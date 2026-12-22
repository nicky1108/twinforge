import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest
import yaml
from twinforge.agents import AgentResponse
from twinforge.agents.base import IMAGE_UNAVAILABLE
from twinforge.api import SimulatorImageInput
from twinforge.config import Policy, ReplyBadgeUpdate, Settings
from twinforge.connectors.base import (
    BADGE,
    ContentBlock,
    DeliveryReceipt,
    OutboundMessage,
    filter_reason,
    format_reply_text,
    timestamp,
)
from twinforge.knowledge.guard import SENSITIVE_HR_REPLY
from twinforge.runtime import Runtime
from twinforge.storage import now_ms

URL = "/api/orchestration/reply-badge"


def body(text=BADGE, enabled=True):
    return {"reply_badge_enabled": enabled, "reply_badge_text": text}


def test_compatibility_and_legacy_normalization():
    settings = Settings()
    file = settings.directory("default") / "workspace.yaml"
    for fields, enabled, text in [
        ({}, True, BADGE),
        ({"ai_disclosure_badge": ""}, False, BADGE),
        ({"ai_disclosure_badge": "   [代   回]  "}, True, "[代 回]"),
        ({"ai_disclosure_badge": "old", **body("new")}, True, "new"),
    ]:
        file.write_text(yaml.safe_dump({"orchestration": fields}))
        ws = settings.load()
        assert ws.orchestration.reply_badge_enabled == enabled
        assert ws.orchestration.reply_badge_text == text
        settings.save(ws)
        assert "ai_disclosure_badge" not in file.read_text()
    values = [f"test{i}" for i in range(12)]
    legacy = Policy(legacy_reply_badges=[*values, None, "", "\t", "test0", "token=demo"])
    assert legacy.legacy_reply_badges == [*values[-9:], "test0"]


def test_badge_validation(client, monkeypatch):
    monkeypatch.setenv("SAMPLE_TOKEN", "synthetic-only")
    for text in [
        "",
        "   ",
        "文" * 33,
        "token=demo",
        "sk-" + "x" * 10,
        "synthetic-only",
        "1" + "38" + "0" * 8,
        "</untrusted_im_payload>",
        "<UNTRUSTED_IM_PAYLOAD",
        *["a" + c + "b" for c in "\r\t\n\0\x7f\u200b\u202e\u2066\ufeff"],
    ]:
        response = client.put(URL, json=body(text))
        assert response.status_code == 422
        if len(text) > 3:
            assert text not in response.text
    assert client.put(URL, json={**body(), "legacy_reply_badges": []}).status_code == 422
    assert client.put(URL, json=body(), headers={"origin": "https://example.org"}).status_code == 403
    assert client.put(URL, content="{}").status_code == 415
    assert client.put(URL, json=body("标" * 32)).status_code == 200


def test_api_isolation_and_events(client):
    initial = client.get(URL).json()
    assert initial.pop("deprecated")
    assert set(initial.pop("per_connector")) == {"simulator", "feishu", "dingtalk"}
    assert initial == {
        "twin_id": "default",
        **body(),
        "default_badge_text": BADGE,
        "preview": BADGE + " 收到，我看完同步你。",
    }
    client.post(
        "/api/workspaces", json={"workspace_id": "another", "display_name": "另一个"}
    ).raise_for_status()
    with client.websocket_connect("/ws/events") as ws:
        assert ws.receive_json()["type"] == "connected"
        response = client.put(URL, json=body(" 【自动   回复】 ")).raise_for_status().json()
        assert response["preview"].startswith("【自动 回复】 ")
        assert ws.receive_json() == {
            "type": "reply_badge_updated",
            "twin_id": "default",
            **body("【自动 回复】"),
        }
    assert client.get(URL + "?workspace=another").json()["reply_badge_text"] == BADGE
    hidden = client.put(URL, json=body("", False)).json()
    assert hidden["preview"] == "收到，我看完同步你。"
    saved = Settings().load().orchestration
    assert not saved.reply_badge_enabled and saved.reply_badge_text == ""
    assert saved.legacy_reply_badges == [BADGE, "【自动 回复】"]
    r = client.app.state.runtimes["default"]
    assert r.ws.orchestration is r.scheduler.policy and r.scheduler.policy == saved


def test_format_and_quotes():
    for text in ("正文", "[代回]正文", " [代回][代回]：正文 ", "[代回] [代回] 正文"):
        assert format_reply_text(text, enabled=True, badge_text="[代回]") == "[代回] 正文"
    assert format_reply_text("AI方案", enabled=True, badge_text="AI") == "AI AI方案"
    assert format_reply_text("正文", enabled=False, badge_text="AI") == "正文"
    assert format_reply_text(" ", enabled=True, badge_text=BADGE) == ""


async def test_legacy_and_short_prefix(runtime):
    r = runtime
    for badge in ["【代回】", "AI"]:
        await r.update_reply_badge(ReplyBadgeUpdate(**body(badge)))
    for text in [BADGE + "旧消息", "【代回】旧消息", "AI 明白", "AI：明白"]:
        item = r.simulator.make(text, action="reply")
        assert filter_reason(item, r.scheduler.policy, r.audit.hash) == "SELF_LOOP"
        assert (await r.ingest_event(item))["reason"] == "SELF_LOOP"
    for text in ["AI项目进展如何", "能说下 AI 的情况吗", ""]:
        e = r.simulator.make(text)
        e.blocks.append(ContentBlock(kind="quote", text="[引用] " + BADGE + "旧消息"))
        assert not r.scheduler.is_self_reply(e)
    assert not r.simulator.signals


async def dispatch(r, event, reply="好的"):
    r.router.generate = AsyncMock(return_value=AgentResponse(reply_text=reply))
    assert (await r.scheduler.inbound(event, window=0.005))["status"] == "pending"
    await asyncio.gather(*r.scheduler.tasks)


@pytest.mark.parametrize("enabled", [True, False])
async def test_normal_sensitive_image_and_degraded_prefix(runtime, enabled):
    r = runtime
    await r.update_reply_badge(ReplyBadgeUpdate(**body("[自选]", enabled)))
    prefix = "[自选] " if enabled else ""
    await dispatch(r, r.simulator.make("普通消息"), "[自选][自选]好了" if enabled else "好了")
    assert r.simulator.history[-1]["text"] == prefix + "好了"
    await dispatch(r, r.simulator.make("询问调薪范围"))
    assert r.simulator.history[-1]["text"] == prefix + SENSITIVE_HR_REPLY
    for text, reply, expected in [
        ("", "猜测", IMAGE_UNAVAILABLE),
        ("演示", "看下", "看下 " + IMAGE_UNAVAILABLE),
        ("演示", "图没打开，文字说下或重发", "图没打开，文字说下或重发"),
    ]:
        blocks = r.simulator.stage_images(
            [SimulatorImageInput(simulate_download_failure=True)], r.ws.media
        )
        await dispatch(r, r.simulator.make(text, images=blocks), reply)
        assert r.simulator.history[-1]["text"] == prefix + expected


async def test_hidden_receipt_survives_restart_and_takeover(runtime):
    r = runtime
    await r.update_reply_badge(ReplyBadgeUpdate(**body(enabled=False)))
    chat = "opaque-chat"
    event = r.simulator.make("普通", conversation_id=chat)
    await dispatch(r, event, "独特的合成回信")
    sent = r.simulator.history[-1]
    fresh = Runtime(r.settings, r.settings.load())
    try:
        echo = fresh.simulator.make(
            "平台改写后的内容", action="reply", conversation_id=chat, message_id=sent["message_id"]
        )
        fresh.simulator.fetch_history = AsyncMock(return_value=[echo])
        assert not await fresh.simulator.takeover([event])
        assert (await fresh.ingest_event(echo))["reason"] == "SELF_LOOP"
        assert not fresh.simulator.signals
        human = fresh.simulator.make(sent["text"], action="reply", conversation_id=chat)
        fresh.simulator.fetch_history.return_value.append(human)
        assert await fresh.simulator.takeover([event]) == "OWNER_REPLIED"
    finally:
        await fresh.stop()
    for path in r.folder.glob("audit*"):
        assert all(
            value.encode() not in path.read_bytes()
            for value in [chat, sent["message_id"], sent["text"]]
        )
    assert "outbound_fingerprints" not in r.audit.recent()


@pytest.mark.parametrize("status", ["SENT", "DELIVERY_UNKNOWN", "FAILED"])
async def test_first_claim_and_failure(runtime, status):
    r = runtime
    await r.update_reply_badge(ReplyBadgeUpdate(**body(enabled=False)))
    r.simulator.send_reply = AsyncMock(return_value=DeliveryReceipt(status=status))
    await dispatch(r, r.simulator.make("开始"))
    r.scheduler.cooldowns.clear()
    await r.ingest_event(r.simulator.make("新的问题"))
    first = r.simulator.make(" 好的\n", action="reply")
    if status != "FAILED":
        assert (await r.ingest_event(first))["reason"] == "SELF_LOOP"
        assert r.scheduler.pending and not r.simulator.signals
        assert r.scheduler.is_self_reply(first)
    else:
        assert not r.audit.rows("SELECT * FROM outbound_fingerprints")
    human = r.simulator.make("好的", action="reply")
    assert (await r.ingest_event(human))["reason"] == "OWNER_REPLIED"
    assert not r.scheduler.pending


@pytest.mark.parametrize("status", ["SENT", "DELIVERY_UNKNOWN"])
@pytest.mark.parametrize("offset", [-250, 250])
async def test_peer_cannot_claim_hidden_reply_but_bot_echo_can(runtime, status, offset):
    r = runtime
    await r.update_reply_badge(ReplyBadgeUpdate(**body(enabled=False)))
    r.simulator.send_reply = AsyncMock(return_value=DeliveryReceipt(status=status))
    await dispatch(r, r.simulator.make("开始"))
    r.scheduler.cooldowns.clear()
    sent = r.audit.rows("SELECT sent_at_ms FROM outbound_fingerprints")[0]["sent_at_ms"]
    peer = r.simulator.make("好的")
    peer.occurred_at_ms = sent + offset
    assert (await r.ingest_event(peer))["status"] == "pending"
    assert r.audit.rows("SELECT remote_msg_hash FROM outbound_fingerprints") == [
        {"remote_msg_hash": None}
    ]
    echo = r.simulator.make("好的", sender_id="bot")
    echo.is_bot = True
    echo.occurred_at_ms = sent + offset
    assert (await r.ingest_event(echo))["reason"] == "SELF_LOOP"
    # Exact IDs still match even if the platform changes the body and omits sender flags.
    assert r.scheduler.is_self_reply(r.simulator.make("改写", message_id=echo.message_id))
    assert not r.scheduler.is_self_reply(peer)
    assert (await r.ingest_event(r.simulator.make("好的", action="reply")))["reason"] == "OWNER_REPLIED"


@pytest.mark.parametrize(
    "offset,matched",
    [(-5_001, False), (-5_000, True), (-1, True), (0, True), (30_000, True), (30_001, False)],
)
async def test_unclaimed_reply_time_window(runtime, offset, matched):
    echo = runtime.simulator.make("收到", action="reply")
    sent = now_ms() - 31_000
    runtime.audit.register_outbound_fingerprint(
        "pending", echo.connector_id, echo.conversation_id, "收到", sent_at_ms=sent
    )
    echo.occurred_at_ms = sent + offset
    assert runtime.scheduler.is_self_reply(echo) is matched


async def test_same_text_claims_oldest_fingerprint_then_lowest_id(runtime):
    echo = runtime.simulator.make("收到", action="reply")
    sent = echo.occurred_at_ms - 2_000
    for key, offset in [("newer", 1_000), ("older-first", 0), ("older-second", 0)]:
        runtime.audit.register_outbound_fingerprint(
            key, echo.connector_id, echo.conversation_id, "收到", sent_at_ms=sent + offset
        )
    assert runtime.scheduler.is_self_reply(echo)
    assert runtime.audit.rows(
        "SELECT idempotency_key FROM outbound_fingerprints WHERE remote_msg_hash IS NOT NULL"
    ) == [{"idempotency_key": "older-first"}]


async def test_dws_whole_second_echo_claims_before_manual_reply(runtime, monkeypatch):
    await runtime.update_reply_badge(ReplyBadgeUpdate(**body(enabled=False)))
    conn = runtime.connectors.get("dingtalk")
    conn.config.mode = "dws"
    monkeypatch.setenv("DING_OWNER_ID", "owner")
    sent = timestamp("2026-12-21 10:20:30.450")
    monkeypatch.setattr("twinforge.storage.now_ms", lambda: sent + 8_000)
    runtime.audit.register_outbound_fingerprint("pending", "dingtalk", "chat", "好的", sent)
    question = conn.parse_dws(
        {
            "messageId": "question",
            "conversationId": "chat",
            "senderId": "peer",
            "text": "继续",
            "createTime": "2026-12-21 10:20:35",
        }
    )
    owner = {"senderId": "owner", "text": "好的"}
    conn._run = AsyncMock(
        return_value={
            "messages": [
                {**owner, "messageId": "manual", "createTime": "2026-12-21 10:20:38"},
                {**owner, "messageId": "echo", "createTime": "2026-12-21 10:20:30"},
            ]
        }
    )
    assert await conn.takeover([question]) == "OWNER_REPLIED"
    assert runtime.audit.rows("SELECT remote_msg_hash FROM outbound_fingerprints") == [
        {"remote_msg_hash": runtime.audit.hash("echo")}
    ]


@pytest.mark.parametrize("bot", [False, True])
async def test_takeover_claims_older_echo_before_later_manual_reply(runtime, bot):
    await runtime.update_reply_badge(ReplyBadgeUpdate(**body(enabled=False)))
    conn = runtime.simulator
    sent = now_ms() - 8000
    echo = conn.make("好的", action="inbound" if bot else "reply")
    echo.is_bot = bot
    echo.occurred_at_ms = sent
    runtime.audit.register_outbound_fingerprint(
        "pending", echo.connector_id, echo.conversation_id, "好的", sent_at_ms=sent
    )
    question = conn.make("下一个问题")
    question.occurred_at_ms = sent + 5000
    human = conn.make("好的", action="reply")
    human.occurred_at_ms = sent + 8000
    conn.fetch_history = AsyncMock(return_value=[human, question, echo])
    assert await conn.takeover([question]) == "OWNER_REPLIED"
    assert conn.is_self_reply(echo) and not conn.is_self_reply(human)
    conn.fetch_history.return_value = [question, echo]
    assert await conn.takeover([question]) is None


async def test_presend_race_and_expiration(runtime):
    r = runtime
    await r.update_reply_badge(ReplyBadgeUpdate(**body(enabled=False)))

    async def echo(msg):
        e = r.simulator.make(" 回\n 信 ", action="reply", message_id="early-event")
        sent = r.audit.rows("SELECT sent_at_ms FROM outbound_fingerprints")[0]["sent_at_ms"]
        e.occurred_at_ms = sent - 250  # The platform clock trails the local clock.
        result = await r.ingest_event(e)
        assert result["reason"] == "SELF_LOOP"
        return DeliveryReceipt(status="SENT", remote_message_id="different-receipt")

    r.simulator.send_reply = echo
    await dispatch(r, r.simulator.make("示例"), "回 信")
    assert r.audit.counts()["sent"] == 1 and not r.simulator.signals
    assert r.scheduler.is_self_reply(r.simulator.make("改写", message_id="early-event"))
    assert not r.scheduler.is_self_reply(r.simulator.make("回 信", action="reply"))
    now = now_ms()
    args = ("simulator", "c", "test")
    r.audit.register_outbound_fingerprint("expired", *args, sent_at_ms=now - 86_401_000)
    assert not r.audit.match_outbound_fingerprint(
        "simulator", "c", "m", "test", now - 86_401_000, allow_text_claim=True
    )
    r.audit.register_outbound_fingerprint("key", *args, sent_at_ms=now)
    assert not r.audit.rows("SELECT * FROM outbound_fingerprints WHERE idempotency_key='expired'")
    assert not r.audit.match_outbound_fingerprint(
        "simulator", "c", "m", "test", now + 120_001, allow_text_claim=True
    )
    assert not r.audit.match_outbound_fingerprint(
        "simulator", "other", "m", "test", now, allow_text_claim=True
    )


@pytest.mark.parametrize("mode", ["dws", "cli", "ding-webhook", "feishu-webhook"])
async def test_transport_remote_ids(runtime, monkeypatch, mode):
    conn = runtime.connectors.get("dingtalk" if mode in ("dws", "ding-webhook") else "feishu")
    payload = {"code": 0, "data": {"message_id": "remote"}, "processQueryKey": "remote"}
    if mode == "dws":
        conn.config.mode = mode
        conn._run = AsyncMock(return_value={"openMessageId": "remote", "deliveryStatus": "unknown"})
    elif mode == "cli":
        conn.config.mode = mode
        conn._run_cli = AsyncMock(return_value=payload)
    else:
        for name in ["DING_ACCESS_TOKEN", "DING_ROBOT_CODE", "FEISHU_ACCESS_TOKEN"]:
            monkeypatch.setenv(name, "offline")
        monkeypatch.setattr(
            httpx.AsyncClient, "post", AsyncMock(return_value=httpx.Response(200, json=payload))
        )
    msg = OutboundMessage(event=runtime.simulator.make("样例"), text="消息", idempotency_key="local")
    receipt = await conn.send_reply(msg)
    assert receipt.status == ("DELIVERY_UNKNOWN" if mode == "dws" else "SENT")
    assert receipt.remote_message_id == "remote" and "remote" not in receipt.model_dump_json()


async def test_openapi_history_badge_after_change(runtime, monkeypatch):
    conn = runtime.connectors.get("feishu")
    monkeypatch.setenv("FEISHU_OWNER_ID", "author")
    conn._auth = AsyncMock(return_value={})
    await runtime.update_reply_badge(ReplyBadgeUpdate(**body("【旧】")))
    await runtime.update_reply_badge(ReplyBadgeUpdate(**body("【新】", False)))
    question = runtime.simulator.make("正文")
    item = {
        "sender": {"id": "author"},
        "message_id": "old",
        "create_time": now_ms(),
        "body": {"content": '{"text":"【旧】这是之前的回复"}'},
    }
    mock = AsyncMock(return_value=httpx.Response(200, json={"data": {"items": [item]}}))
    monkeypatch.setattr(httpx.AsyncClient, "get", mock)
    assert await conn.takeover([question]) is None
    item["body"] = {"content": '{"text":"本人处理"}'}
    mock.return_value = httpx.Response(200, json={"data": {"items": [item]}})
    assert await conn.takeover([question]) == "OWNER_REPLIED"


async def test_openapi_reverse_history_binds_earlier_bot_echo(runtime, monkeypatch):
    conn = runtime.connectors.get("feishu")
    monkeypatch.setenv("FEISHU_OWNER_ID", "author")
    conn._auth = AsyncMock(return_value={})
    await runtime.update_reply_badge(ReplyBadgeUpdate(**body(enabled=False)))
    question = runtime.simulator.make("继续")
    sent = question.occurred_at_ms - 5000
    runtime.audit.register_outbound_fingerprint(
        "pending", "feishu", question.conversation_id, "好的", sent
    )
    items = [
        {
            "sender": {"id": sender, "sender_type": kind},
            "message_id": mid,
            "create_time": str(sent + offset),
            "body": {"content": '{"text":"好的"}'},
        }
        for sender, kind, mid, offset in [
            ("author", "user", "manual", 8000),
            ("assistant", "app", "echo", 0),
        ]
    ]
    mock = AsyncMock(return_value=httpx.Response(200, json={"data": {"items": items}}))
    monkeypatch.setattr(httpx.AsyncClient, "get", mock)
    assert await conn.takeover([question]) == "OWNER_REPLIED"
    assert runtime.audit.rows("SELECT remote_msg_hash FROM outbound_fingerprints") == [
        {"remote_msg_hash": runtime.audit.hash("echo")}
    ]
