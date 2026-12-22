"""Synthetic conversations, in-memory history and read-only transport contracts."""

import asyncio
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from twinforge.agents import AgentResponse
from twinforge.config import DingConfig, FeishuConfig
from twinforge.connectors.base import BADGE, ContentBlock, EventEnvelope
from twinforge.connectors.dingtalk import DingTalkConnector
from twinforge.connectors.feishu import FeishuConnector
from twinforge.connectors.simulator import Simulator
from twinforge.context.conversation import (
    OMITTED,
    ConversationBuffer,
    ConversationContext,
    build_conversation_context,
    format_relative_time,
)
from twinforge.context.decision import (
    detect_must_reply_signals,
    evaluate_reply_decision,
    is_pure_cliche,
    strip_trailing_cliche,
)

NOW = 1_800_000_000_000


def event(text, age=0, mid="current", *, owner=False, chat="synthetic-chat", kind="text"):
    return EventEnvelope(
        platform="dingtalk",
        connector_id="dingtalk",
        conversation_id=chat,
        event_id=mid,
        message_id=mid,
        sender_id="synthetic-sender",
        sender_display_name="colleague_a",
        is_from_owner=owner,
        occurred_at_ms=NOW - age * 1000,
        trust_zone="internal_dm",
        blocks=[ContentBlock(kind=kind, text=text)],
    )


@pytest.mark.parametrize(
    ("age", "label"),
    [
        (-5, "刚刚"),
        (0, "刚刚"),
        (44, "刚刚"),
        (45, "45秒前"),
        (59, "59秒前"),
        (60, "1分钟前"),
        (180, "3分钟前"),
        (7200, "2小时前"),
        (86400, "昨天"),
        (172800, "2天前"),
    ],
)
def test_relative_time(age, label):
    assert format_relative_time(NOW - age * 1000, NOW) == label


def test_merge_dedup_sort_and_relative_time():
    buf = ConversationBuffer()
    key = ("dingtalk", "synthetic-chat")
    current = event("可以")
    buf.record_event(current)
    buf.record_event(event("缓存版本", 180, "owner", owner=True))
    buf.record_outbound(*key, "local", BADGE + " 计划  已发", NOW - 3590_000)
    buf.record_event(event("缓存独有", 300, "local-only"))
    ctx = build_conversation_context(
        [current],
        remote_history=[
            current,
            event("酒店同步", 180, "owner", owner=True),
            event("计划 已发", 3600, "remote", owner=True),
            event("开始", 7200, "first"),
            event("含标记", 450, "hidden", owner=True),
            event("未来", -6, "skew"),
            event("过期", 86401, "expired"),
            event("隔壁会话", 1, "another", chat="other"),
        ],
        cached_turns=buf.recent(*key, now_at_ms=NOW),
        is_self_reply=lambda e: e.message_id == "hidden",
    )
    assert (
        ctx.source == "remote+local_cache" and ctx.history_count == 5 and ctx.current_batch_count == 1
    )
    assert [t.role for t in ctx.turns] == ["other", "assistant", "assistant", "other", "self", "other"]
    assert [t.text for t in ctx.turns] == [
        "开始",
        "计划 已发",
        "含标记",
        "缓存独有",
        "酒店同步",
        "可以",
    ]
    assert ctx.prompt_turns()[-1] == {
        "sender": "我",
        "text": "酒店同步",
        "relative_time": "3分钟前",
        "role": "self",
    }
    assert (
        ctx.time_span_sec == 7200
        and ctx.has_recent_owner_message
        and ctx.last_owner_message_age_sec == 180
    )
    assert ctx.last_before_batch_role == "self" and "可以" not in ctx.history_search_text()
    summary = json.dumps(ctx.audit_summary(), ensure_ascii=False)
    assert all(s not in summary for s in ("酒店同步", "synthetic", "colleague_a", "计划", "hidden"))
    assert buf.recent(*key, now_at_ms=NOW)[1].text == "缓存版本"


def test_recalled_and_sensitive_history_filtered():
    buf = ConversationBuffer()
    msg = event("撤回正文", 100, "discard")
    recall = msg.model_copy(update={"event_kind": "message_recalled"})
    buf.record_event(msg)
    key = ("dingtalk", "synthetic-chat")
    cached = buf.recent(*key, now_at_ms=NOW)
    buf.record_event(recall)
    assert not buf.recent(*key, now_at_ms=NOW)
    ctx = build_conversation_context(
        [event("明天呢")],
        remote_history=[
            msg,
            recall,
            event("上月工资", 60, "hr"),
            event("password=example", 55, "secret"),
            event("", 35, "audio", kind="voice"),
            event("", -5, "photo", kind="image"),
        ],
        cached_turns=cached,
    )
    assert [t.text for t in ctx.turns[:-1]] == [OMITTED, "[已脱敏]", "[语音]", "[图片]"]
    assert ctx.turns[-2].relative_time == "刚刚" and OMITTED not in ctx.history_search_text()
    assert "example" not in str(ctx.prompt_turns())


def test_limits_and_trust_zones():
    buf = ConversationBuffer(max_conversations=2)
    for i in range(33):
        buf.record_event(event(str(i) + "字" * 320, i, str(i)))
    buf.record_event(event("乙", chat="b"))
    key = ("dingtalk", "synthetic-chat")
    rows = buf.recent(*key, now_at_ms=NOW)
    assert len(rows) == 30 and all(len(t.text) == 300 for t in rows)
    buf.record_event(event("丙", chat="c"))
    assert not buf.recent("dingtalk", "b", now_at_ms=NOW)
    ctx = build_conversation_context([event("测试")], cached_turns=rows, max_total_chars=650)
    assert sum(len(t.text) for t in ctx.turns[:-1]) == 650 and ctx.history_count == 3
    assert ctx.turns[-2].message_id == "3" and len(rows[2].text) == 300
    changed = event("外部").model_copy(update={"trust_zone": "external"})
    assert (
        build_conversation_context(
            [changed], cached_turns=rows, remote_history=[event("私有", 3, "private")]
        ).source
        == "none"
    )
    assert not buf.recent(*key, now_at_ms=NOW + 21601_000)


def test_session_anchor_survives_rolling_history_and_recall():
    buf = ConversationBuffer()
    key = ("dingtalk", "synthetic-chat")
    buf.record_event(event("开始", mid="first"))
    anchor = buf.session_anchor(*key)
    for i in range(60):
        buf.record_event(event("后续消息", mid=str(i)))
        assert buf.session_anchor(*key) == anchor
    buf.remove_message(*key, "30")
    buf.record_outbound(*key, "out", "代回", NOW)
    assert len(buf.recent(*key, now_at_ms=NOW)) == 30
    assert buf.session_anchor(*key) == anchor


def test_session_generations_are_scoped_to_conversation_and_connector():
    buf = ConversationBuffer()
    first, other, separate = ("dingtalk", "a"), ("dingtalk", "b"), ("feishu", "a")
    for key in (first, other, separate):
        buf.record_outbound(*key, "same-id", "示例", NOW)
    initial = {key: buf.session_anchor(*key) for key in (first, other, separate)}
    buf.clear_conversation(*first)
    assert not buf.recent(*first, now_at_ms=NOW)
    buf.record_outbound(*first, "same-id", "重新开始", NOW)
    after_clear = buf.session_anchor(*first)
    assert after_clear != initial[first]
    assert buf.session_anchor(*other) == initial[other]
    buf.clear_connector("dingtalk")
    for key in (first, other):
        assert not buf.recent(*key, now_at_ms=NOW)
        buf.record_outbound(*key, "same-id", "新连接", NOW)
    assert buf.session_anchor(*first) not in (initial[first], after_clear)
    assert buf.session_anchor(*other) != initial[other]
    assert buf.session_anchor(*separate) == initial[separate]
    assert buf.recent(*separate, now_at_ms=NOW)


@pytest.mark.parametrize("read_before_append", [True, False])
def test_session_rotates_once_only_after_full_ttl_expiry(read_before_append):
    buf = ConversationBuffer(ttl_sec=10)
    key = ("dingtalk", "synthetic-chat")
    buf.record_event(event("旧消息", 10, "old"))
    buf.record_event(event("新消息", 2, "new"))
    anchor = buf.session_anchor(*key)
    assert not buf.recent(*key, now_at_ms=NOW + 1000, max_age_sec=1)
    assert [t.message_id for t in buf.recent(*key, now_at_ms=NOW + 8000)] == ["new"]
    assert buf.session_anchor(*key) == anchor

    later = NOW + 8001
    if read_before_append:
        assert not buf.recent(*key, now_at_ms=later)
        rotated = buf.session_anchor(*key)
        assert not buf.recent(*key, now_at_ms=later)
        assert buf.session_anchor(*key) == rotated
    # The scheduler normally appends the next turn before requesting recent history.
    buf.record_outbound(*key, "new", "新一轮", later)
    assert buf.session_anchor(*key) != anchor
    if read_before_append:
        assert buf.session_anchor(*key) == rotated
    assert [t.text for t in buf.recent(*key, now_at_ms=later)] == ["新一轮"]


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (TimeoutError(), "REMOTE_TIMEOUT"),
        (RuntimeError("hidden"), "REMOTE_ERROR"),
        (PermissionError(), "REMOTE_ERROR"),
        (httpx.ReadTimeout("hidden"), "REMOTE_TIMEOUT"),
        (httpx.ConnectError("hidden"), "REMOTE_ERROR"),
    ],
)
async def test_remote_history_degrades_gracefully(error, reason):
    conn = FeishuConnector()
    conn.fetch_history = AsyncMock(side_effect=error)
    current = event("收到")
    rows, degraded, code = await conn.fetch_context_history([current])
    assert (rows, degraded, code) == ([], True, reason)
    conn.fetch_history.assert_awaited_once_with(
        current.conversation_id, mark_as_read=False, conversation_type="dm", trust_zone="internal_dm"
    )
    buf = ConversationBuffer()
    buf.record_event(event("已同步", 180, "before", owner=True))
    ctx = build_conversation_context(
        [current],
        remote_history=rows,
        cached_turns=buf.recent(current.connector_id, current.conversation_id, now_at_ms=NOW),
        remote_degraded=degraded,
        degrade_reason=code,
    )
    assert ctx.source == "local_cache" and ctx.degraded and ctx.degrade_reason == reason
    with pytest.raises(type(error)):
        await conn.takeover([current])


async def test_timeout_cancels_optional_lookup():
    conn = Simulator()

    async def stall(*args, **kwargs):
        await asyncio.sleep(5)

    conn.fetch_history = stall
    assert await conn.fetch_context_history([conn.make("示例")], timeout_sec=0.01) == (
        [],
        True,
        "REMOTE_TIMEOUT",
    )


async def test_dingtalk_owner_empty_bug_and_group_type(monkeypatch):
    monkeypatch.delenv("DING_OWNER_ID", raising=False)
    conn = DingTalkConnector(config=DingConfig(mode="dws", internal=True))
    data = {"conversationId": "room", "messageId": "demo", "text": "合成"}
    assert not conn.parse(data).is_from_owner
    for field in ("isSelf", "is_self", "isMine", "is_from_owner"):
        assert conn.parse({**data, field: True}).is_from_owner
    group = conn.parse({**data, "conversation_type": "group", "senderId": "guest"})
    conn._run = AsyncMock(
        return_value={
            "messages": [data, {**data, "conversationType": None}, {**data, "conversationType": ""}]
        }
    )
    rows = await conn.history_for([group])
    assert [(row.conversation_type, row.trust_zone) for row in rows] == [
        ("group", "internal_group")
    ] * 3
    conn._run.assert_awaited_once_with(
        "+chat-messages", "--group", "room", "--limit", "15", "--no-reactions"
    )
    with pytest.raises(ValueError):
        await conn.fetch_history("room", mark_as_read=True)
    conn.config.mode = "webhook"
    assert not await conn.history_for([group])
    assert conn._run.await_count == 1


@pytest.mark.parametrize(
    ("owner", "sid", "expected"),
    [("", "", False), ("", "guest", False), ("me", "guest", False), ("me", "me", True)],
)
def test_feishu_owner_requires_configured_identity(monkeypatch, owner, sid, expected):
    monkeypatch.setenv("FEISHU_OWNER_ID", owner)
    if not sid:
        # Inspect both parsers' flags before EventEnvelope rejects an empty sender ID.
        monkeypatch.setattr("twinforge.connectors.feishu.EventEnvelope", EventEnvelope.model_construct)
    conn = FeishuConnector()
    message = {"chat_id": "room", "message_id": "demo", "message_type": "text"}
    sender = {"sender_id": {"open_id": sid}}
    payload = {
        "header": {"event_id": "demo", "event_type": "im.message.receive_v1"},
        "event": {"message": message, "sender": sender},
    }
    assert conn.parse(payload).is_from_owner is expected
    assert conn.parse_cli({**message, "sender": sender}).is_from_owner is expected


@pytest.mark.parametrize("mode", ["cli", "webhook"])
async def test_feishu_history_inherits_group_and_sender(mode, monkeypatch):
    monkeypatch.setenv("FEISHU_OWNER_ID", "owner")
    conn = FeishuConnector(config=FeishuConfig(mode=mode))
    row = {
        "sender": {"id": "demo", "name": "colleague_b"},
        "message_id": "earlier",
        "create_time": str(NOW - 10000),
        "msg_type": "text",
        "body": {"content": json.dumps({"text": "示例"})},
    }
    data = {"data": {"items": [row]}}
    conn._run_cli = AsyncMock(return_value=data)
    conn._auth = AsyncMock(return_value={})
    monkeypatch.setattr(
        httpx.AsyncClient, "get", AsyncMock(return_value=httpx.Response(200, json=data))
    )
    group = event("测试").model_copy(
        update={"trust_zone": "internal_group", "conversation_type": "group"}
    )
    history = await conn.history_for([group])
    assert history[0].sender_display_name == "colleague_b"
    assert history[0].trust_zone == "internal_group" and history[0].conversation_type == "group"
    with pytest.raises(ValueError):
        await conn.fetch_history("room", mark_as_read=True)


@pytest.mark.parametrize(
    ("parts", "signal"),
    [
        (["可以，我和 colleague_a 在一块"], None),
        (["可以", "我和 colleague_a 在一块"], None),
        (["好的收到"], None),
        (["明天几点在大堂碰面？"], "question"),
        (["能否过来"], "question"),
        (["什么时候出发"], "question"),
        (["还有什么问题"], "question"),
        (["没什么问题吗"], "question"),
        (["收到，辛苦你了", "材料什么时候到"], "question"),
        (["麻烦把行程单发我一下"], "action_request"),
        (["辛苦你帮我查一下"], "action_request"),
        (["辛苦你了解情况"], "action_request"),
        (["没什么事，帮我查一下"], "action_request"),
        (["晚饭改到七点半吧"], "schedule_change"),
        (["星桥评审结果出来了吗"], "pending_follow_up"),
        (["可", "以，明天几", "点集合"], "question"),
    ],
)
def test_must_reply_guard_matrix(parts, signal):
    hits = detect_must_reply_signals(
        [event(text, mid=str(i)) for i, text in enumerate(parts)], ConversationContext(history_count=1)
    )
    assert signal in hits if signal else not hits


@pytest.mark.parametrize(
    "parts",
    [
        ["好的，没什么问题"],
        ["没啥问题，辛苦你了！"],
        ["好的，没什么事了"],
        ["没啥事，谢谢"],
        ["收到，辛苦你了"],
        ["好的，没", "什么问题"],
        ["收到，辛苦你", "了。"],
    ],
)
def test_pleasantries_allow_no_reply_with_or_without_history(parts):
    events = [event(text, mid=str(i)) for i, text in enumerate(parts)]
    for count in (0, 1):
        ctx = ConversationContext(history_count=count)
        assert not detect_must_reply_signals(events, ctx)


def test_must_reply_cold_start_images_and_hr():
    ctx = ConversationContext()
    assert "cold_start_substantive" in detect_must_reply_signals(
        [event("周五下午一起对下接口方案")], ctx
    )
    assert not detect_must_reply_signals([event("好的，收到，谢谢")], ctx)
    assert detect_must_reply_signals([event("没什么问题，预算有变")], ctx) == ["cold_start_substantive"]
    assert detect_must_reply_signals([event("", kind="image")], ctx, sensitive=True) == [
        "sensitive_hr",
        "has_images",
    ]


@pytest.mark.parametrize(
    "cliche",
    [
        "好的，知道了，这边我确认一下具体安排再回你。",
        "收到，感谢您的反馈！",
        "请问还有什么可以帮您？",
        "这边为您核实",
        "如有需要请随时联系",
    ],
)
def test_cliche_guard_suppresses_or_strips(cliche):
    ctx = ConversationContext(history_count=1, last_before_batch_role="self")
    assert is_pure_cliche(cliche)
    decision = evaluate_reply_decision(AgentResponse(reply_text=cliche), [event("好")], ctx, {})
    assert decision.action == "no_reply" and decision.cliche_guard_triggered
    assert decision.reason_code == "CLICHE_SUPPRESSED_NO_REPLY"
    answer = AgentResponse(reply_text="明早九点。如有需要请随时联系。")
    decision = evaluate_reply_decision(answer, [event("几点？")], ctx, {})
    assert decision.action == "reply" and decision.cliche_guard_triggered and not decision.retry
    assert answer.reply_text == "明早九点。"
    assert strip_trailing_cliche("感谢您的反馈") == "感谢您的反馈"
    assert not is_pure_cliche("感谢您的反馈，集合时间改到九点。")
