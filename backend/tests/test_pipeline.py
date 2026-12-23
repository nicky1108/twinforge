import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from twinforge.agents import AgentResponse
from twinforge.connectors.base import BADGE, DeliveryReceipt
from twinforge.runtime import Runtime
from twinforge.storage import now_ms


async def inbound(r, text="星桥", seconds=0.025, **kwargs):
    return await r.scheduler.inbound(r.simulator.make(text=text, **kwargs), window=seconds)


async def settle(r):
    async with asyncio.timeout(1):
        while r.scheduler.tasks:
            await asyncio.gather(*r.scheduler.tasks, return_exceptions=True)


def decisions(r):
    return r.audit.recent()["decisions"]


async def test_reset_merge_idempotency_restart(runtime):
    r = runtime
    result = await inbound(r, event_id="event-A", message_id="msg-a", seconds=0.13)
    await asyncio.sleep(0.06)
    next_event = await inbound(r, text="再问一下", seconds=0.13)
    assert result["batch_id"] == next_event["batch_id"]
    assert next_event["count"] == 2
    assert result["deadline_ms"] < next_event["deadline_ms"]
    await asyncio.sleep(0.085)
    assert not r.audit.counts()["sent"]
    await settle(r)
    assert [x["outcome"] for x in decisions(r)] == ["SENT", "PROCEED", "QUEUED", "MERGED", "QUEUED"]
    merged = next(x for x in decisions(r) if x["trace_id"] == result["trace_id"])
    assert merged["outcome"] == "MERGED" and merged["batch_id"] == next_event["batch_id"]
    assert "星桥 / 再问一下" in r.simulator.history[-1]["text"]
    assert r.simulator.history[-1]["text"].startswith(BADGE)
    fresh = Runtime(r.settings, r.ws)
    assert (await inbound(fresh, event_id="event-A", message_id="different"))["status"] == "duplicate"
    assert (await inbound(fresh, event_id="event-B", message_id="msg-a"))["status"] == "duplicate"
    assert fresh.audit.counts()["events"] == 2
    assert not fresh.scheduler.pending


async def test_follow_up_deadline_respects_total_wait_limit(runtime):
    r = runtime
    r.scheduler.policy.max_batch_wait_sec = 120
    await inbound(r, seconds=30)
    batch = r.scheduler.pending[("simulator", "demo-dm")]
    batch.started -= 110
    result = await inbound(r, seconds=30)
    assert result["count"] == 2
    assert batch.deadline == batch.started + 120


async def test_concurrent_replays_and_max_wait(runtime):
    r = runtime
    r.scheduler.policy.max_batch_wait_sec = 0.06
    results = await asyncio.gather(*(inbound(r, event_id="uniq", seconds=0.06) for _ in range(20)))
    assert [a["status"] for a in results].count("duplicate") == 19
    assert results[0]["deadline_ms"] - now_ms() <= 65
    await settle(r)
    assert r.audit.counts()["sent"] == 1


@pytest.mark.parametrize(
    "action,reason", [("reply", "OWNER_REPLIED"), ("read", "READ_STATUS_TRUE"), ("recall", "RECALLED")]
)
async def test_cancel(runtime, action, reason):
    r = runtime
    await inbound(r, seconds=1)
    await asyncio.sleep(0.005)
    await inbound(r, action=action)
    assert not r.scheduler.pending
    await settle(r)
    assert any(x["outcome"].startswith("ABORTED") and x["reason_code"] == reason for x in decisions(r))
    assert not r.audit.recent()["outbound"]


async def test_recall_partial(runtime):
    r = runtime
    await inbound(r, text="保留")
    await inbound(r, text="撤回", message_id="m")
    await inbound(r, action="recall", message_id="m")
    await settle(r)
    assert "保留" in r.simulator.history[-1]["text"]
    assert "撤回" not in r.simulator.history[-1]["text"]


@pytest.mark.parametrize("phase,stage", [(1, "inbound"), (2, "silence_expire"), (3, "pre_send")])
async def test_guards(runtime, phase, stage):
    r = runtime
    r.simulator.fetch_history = AsyncMock(return_value=[])
    r.simulator.check_read_state = AsyncMock(side_effect=[False] * (phase - 1) + [True])
    r.router.generate = AsyncMock(return_value=AgentResponse(reply_text="test"))
    await inbound(r)
    await settle(r)
    assert decisions(r)[0]["stage"] == stage
    assert decisions(r)[0]["reason_code"] == "READ_STATUS_TRUE"
    assert r.router.generate.await_count == int(phase == 3)
    assert all(not c.kwargs["mark_as_read"] for c in r.simulator.fetch_history.await_args_list)
    assert not r.audit.recent()["outbound"]


async def test_during_inference(runtime):
    r = runtime
    called = asyncio.Event()

    async def delayed(req):
        called.set()
        await asyncio.sleep(5)

    r.router.generate = delayed
    await inbound(r)
    await asyncio.wait_for(called.wait(), 1)
    await inbound(r, action="reply")
    await settle(r)
    assert decisions(r)[1]["outcome"] == "ABORTED_BEFORE_SEND"
    assert not r.audit.counts()["sent"]


async def test_no_retry_after_uncertain_delivery(runtime):
    r = runtime
    r.simulator.send_reply = AsyncMock(side_effect=TimeoutError)
    await inbound(r)
    await settle(r)
    assert r.audit.recent()["outbound"][0]["delivery_status"] == "DELIVERY_UNKNOWN"
    assert (await inbound(r))["reason"] == "COOLDOWN"
    assert r.simulator.send_reply.await_count == 1


async def test_audit_privacy_and_wal(runtime):
    r = runtime
    raw = ["unique-event-ref", "unique-message-ref", "unique-sender-ref", "unique-chat-ref"]
    await inbound(
        r,
        text=" ".join(raw),
        event_id=raw[0],
        message_id=raw[1],
        sender_id=raw[2],
        conversation_id=raw[3],
    )
    await settle(r)
    with r.audit.connect() as db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert db.execute("PRAGMA foreign_keys").fetchone()[0]
    assert r.audit.path.stat().st_mode & 0o777 == 0o600
    data = r.audit.recent()
    assert data["events"][0]["sender_hash"] == r.audit.hash(raw[2])
    assert len(data["events"][0]["conv_hash"]) == 64
    assert all(s not in str(data) for s in raw)
    for path in r.folder.glob("audit*"):
        assert not any(s.encode() in path.read_bytes() for s in raw)


async def test_group_directed_and_isolated(runtime):
    r = runtime
    assert (await inbound(r, mention=False, conversation_type="group"))["reason"] == "NOT_DIRECTED"
    await inbound(r, conversation_type="group", conversation_id="group1")
    await inbound(r)
    await inbound(r, action="read")
    await settle(r)
    assert r.audit.counts()["sent"] == 1
    assert r.simulator.history[-1]["conversation_id"] == "group1"


async def test_official_and_loop_filters(runtime):
    r = runtime
    bot = r.simulator.make("你好")
    bot.sender_display_name = "支付助手"
    assert (await r.scheduler.inbound(bot))["reason"] == "FILTERED_ASSISTANT_ACCOUNT"
    assert (await inbound(r, text=BADGE + "确认"))["reason"] == "SELF_LOOP"
    assert (await inbound(r, is_read=True))["reason"] == "READ_STATUS_TRUE"
    r.ws.orchestration.allowed_sender_hashes = [r.audit.hash("user")]
    assert (await inbound(r))["reason"] == "BLOCKED_SENDER"
    r.ws.orchestration.blocked_conversation_hashes = [r.audit.hash("demo-dm")]
    assert (await inbound(r, sender_id="user"))["reason"] == "BLOCKED_CONVERSATION"


async def test_voice_pipeline_and_cleanup(runtime, tmp_path):
    import sys

    from twinforge.connectors.base import ContentBlock

    r = runtime
    tool = tmp_path / "media-process"
    tool.write_text(
        f"#!{sys.executable}\nfrom pathlib import Path\nimport sys\nprint(Path(sys.argv[1]).read_text())"
    )
    tool.chmod(0o700)
    r.ws.media.voice_to_text = tool
    paths = []

    async def fake_download(e, block, directory):
        source = directory / "test.dat"
        source.write_text("示例片段")
        paths.append(source)
        return source

    r.simulator.download_media = fake_download
    event = r.simulator.make()
    event.blocks = [ContentBlock(kind="voice", media_ref="handle")]
    await r.scheduler.inbound(event, 0.04)
    await settle(r)
    assert paths and not paths[0].parent.exists()
    assert "语音转写" in r.simulator.history[-1]["text"]
    assert r.audit.counts()["sent"] == 1


async def test_voice_skip_without_processor(runtime):
    from twinforge.connectors.base import ContentBlock

    event = runtime.simulator.make()
    event.blocks = [ContentBlock(kind="voice", media_ref="handle")]
    await runtime.scheduler.inbound(event, 0.01)
    await settle(runtime)
    assert not runtime.audit.counts()["sent"]
    assert decisions(runtime)[0]["reason_code"] == "MEDIA_UNAVAILABLE"


async def test_sensitive_response_is_blocked(runtime):
    import secrets

    value = secrets.token_urlsafe()
    runtime.router.generate = AsyncMock(return_value=AgentResponse(reply_text="Bearer " + value))
    await inbound(runtime, text="Bearer " + value)
    await settle(runtime)
    assert value not in str(runtime.simulator.history)
    assert decisions(runtime)[0]["reason_code"] == "SENSITIVE_REPLY"
    assert runtime.audit.counts()["sent"] == 0


@pytest.mark.parametrize("mode,is_read", [("owner_read", False), ("owner_reply", True)])
@pytest.mark.parametrize(
    ("fields", "rule", "value", "code"),
    [
        (
            {"sender_type": "digital_employee", "message_type": "work_notice"},
            "filter_bots_and_digital_employees",
            "digital_employee",
            "BOT_OR_DIGITAL_EMPLOYEE",
        ),
        ({"sender_type": "app"}, "filter_bots_and_digital_employees", "app", "BOT_OR_DIGITAL_EMPLOYEE"),
        ({"sender_type": "bot"}, "filter_bots_and_digital_employees", "bot", "BOT_OR_DIGITAL_EMPLOYEE"),
        (
            {"message_type": "work_notice"},
            "filter_system_and_functional_messages",
            "work_notice",
            "SYSTEM_OR_FUNCTIONAL",
        ),
        ({"sender_type": "assistant"}, "filter_assistant_accounts", "assistant", "ASSISTANT_ACCOUNT"),
        ({"sender_display_name": "示例提醒号"}, "assistant_keywords", "提醒", "ASSISTANT_ACCOUNT"),
        ({"sender_id": "test-pipeline-src"}, "ignored_sender_keywords", "pipeline", "CUSTOM_SENDER"),
        ({"message_type": "post"}, "ignored_message_types", "post", "CUSTOM_MESSAGE_TYPE"),
        ({"text": "Demo 请确认这条合成待办"}, "ignored_text_patterns", "^demo", "CUSTOM_TEXT"),
        ({"text": "请确认这条合成待办 (a+)+$"}, "ignored_text_patterns", "(a+)+$", "CUSTOM_TEXT"),
    ],
)
async def test_message_filters_are_side_effect_free(
    runtime, monkeypatch, fields, rule, value, code, mode, is_read
):
    import json

    from twinforge.config import MessageFilterPolicy

    r = runtime
    scheduler = r.scheduler
    r.ws.graph_context.extract_ledger_from_messages = True
    policy = r.ws.simulator.reply_policy
    policy.takeover_detection_mode = mode
    policy.message_filter = MessageFilterPolicy(
        ignored_sender_keywords=["pipeline"],
        ignored_message_types=["post"],
        ignored_text_patterns=["^demo", "(a+)+$"],
    )
    r.router.generate = AsyncMock()
    extract = Mock()
    monkeypatch.setattr("twinforge.silence.extract_message_signal", extract)
    route = Mock(wraps=r.hosting.resolve_route)
    monkeypatch.setattr(r.hosting, "resolve_route", route)
    params = {
        "text": "请确认合成待办样例",
        "sender_id": "synthetic-id",
        "sender_display_name": "合成来源",
        **fields,
    }
    e = r.simulator.make(is_read=is_read, **params)
    key = e.connector_id, e.conversation_id
    scheduler.cooldowns[key] = (0, scheduler.policy.max_consecutive_auto_replies)
    before = scheduler.cooldowns.copy()
    result = await scheduler.inbound(e, context_messages=[{"role": "self", "text": "合成前文"}])
    assert result["status"] == "skipped" and result["reason"] == "FILTERED_" + code
    assert result["matched_rule"] == rule and result["matched_value"] == value
    assert not scheduler.pending and scheduler.cooldowns == before and not scheduler.tasks
    assert not scheduler.conv_buffer.recent(*key, now_at_ms=now_ms())
    r.router.generate.assert_not_awaited()
    route.assert_not_called()
    extract.assert_not_called()
    assert not await r.simulator.fetch_history(e.conversation_id)
    trace = r.audit.trace(e.trace_id)
    assert trace["summary"]["latest_status"] == "SKIPPED"
    meta = trace["summary"]["applied_rule"]
    assert meta["matched_value"] == value and meta["matched_rule"] == rule
    assert meta["message_filter_match"] == {
        "reason_code": result["reason"],
        "matched_rule": rule,
        "matched_value": value,
        "sender_type": e.sender_type,
        "message_type": e.message_type,
    }
    for raw in (e.text, e.sender_id, e.sender_display_name):
        assert raw not in json.dumps(trace, ensure_ascii=False)
        assert all(raw.encode() not in file.read_bytes() for file in r.folder.glob("audit*"))


@pytest.mark.parametrize(
    ("flag", "fields"),
    [
        ("filter_bots_and_digital_employees", {"sender_type": "bot"}),
        ("filter_system_and_functional_messages", {"message_type": "card"}),
        ("filter_assistant_accounts", {"sender_display_name": "示例助手"}),
    ],
)
async def test_switches_and_allowlist(runtime, flag, fields):
    r = runtime
    rules = r.ws.simulator.reply_policy.message_filter
    initial = await inbound(r, **fields)
    assert initial["reason"].startswith("FILTERED_")
    setattr(rules, flag, False)
    assert (await inbound(r, **fields))["status"] == "pending"
    setattr(rules, flag, True)
    rules.allowed_senders = ["test-user", "审核助手"]
    rules.ignored_message_types = ["text", "card"]
    assert (await inbound(r, sender_id="TEST-USER ", **fields))["status"] == "pending"
    assert (await inbound(r, sender_display_name=" 审核助手 "))["status"] == "pending"
    assert (await inbound(r, sender_display_name="审核助手2"))["reason"] == "FILTERED_ASSISTANT_ACCOUNT"
    assert (await inbound(r, sender_id="test-user-2"))["reason"] == "FILTERED_CUSTOM_MESSAGE_TYPE"
    assert (await inbound(r, sender_id="test-user", text=BADGE + " 合成"))["reason"] == "SELF_LOOP"
    r.ws.orchestration.blocked_sender_hashes = [r.audit.hash("test-user")]
    assert (await inbound(r, sender_id="test-user"))["reason"] == "BLOCKED_SENDER"
    r.ws.orchestration.blocked_conversation_hashes = [r.audit.hash("demo-dm")]
    assert (await inbound(r, sender_display_name="审核助手"))["reason"] == "BLOCKED_CONVERSATION"
    assert len(r.scheduler.pending["simulator", "demo-dm"].events) == 3


@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        ({"action": "reply"}, "OWNER_REPLIED"),
        ({"trust_zone": "owner_self"}, "OWNER_REPLIED"),
        ({"action": "recall"}, "RECALLED"),
        ({"action": "read"}, "READ_STATUS_TRUE"),
        ({"is_read": True}, "READ_STATUS_TRUE"),
    ],
)
async def test_control_signals_survive_filters(runtime, fields, reason):
    r = runtime
    key = "simulator", "demo-dm"
    await inbound(r, seconds=5)
    r.ws.simulator.reply_policy.message_filter.ignored_text_patterns = ["合成"]
    e = r.simulator.make("合成信号", sender_display_name="示例助手", **fields)
    e.sender_type = "bot"
    e.is_system_message = True
    assert (await r.ingest_event(e))["reason"] == reason
    assert not r.scheduler.pending
    if reason == "OWNER_REPLIED":
        turns = r.scheduler.conv_buffer.recent(*key, now_at_ms=now_ms())
        assert turns[-1].role == "self" and turns[-1].text == e.text
    if reason == "RECALLED":
        assert not r.scheduler.conv_buffer.recent(*key, now_at_ms=now_ms())
    if reason == "READ_STATUS_TRUE":
        assert r.scheduler.pause_for(key)["trigger_mode"] == "owner_read"
        assert any(
            d["outcome"] == "ABORTED_HUMAN_TAKEOVER" and d["reason_code"] == reason
            for d in decisions(r)
        )
        assert [t.text for t in r.scheduler.conv_buffer.recent(*key, now_at_ms=now_ms())] == ["星桥"]


@pytest.mark.parametrize(
    "fields",
    [
        {"sender_id": "blocked"},
        {"sender_id": "blocked-allowed", "sender_type": "bot"},
        {"sender_display_name": "合成助手"},
        {"sender_type": "digital_employee"},
        {"message_type": "work_notice"},
        {"sender_id": "custom-source"},
    ],
)
async def test_read_takeover_excludes_filtered_content(runtime, monkeypatch, fields):
    r = runtime
    policy = r.ws.simulator.reply_policy
    policy.takeover_detection_mode = "owner_read"
    policy.message_filter.allowed_senders = ["blocked-allowed"]
    policy.message_filter.ignored_sender_keywords = ["custom-source"]
    r.ws.orchestration.blocked_sender_hashes = [r.audit.hash(s) for s in ("blocked", "blocked-allowed")]
    r.ws.graph_context.extract_ledger_from_messages = True
    extract = Mock(return_value=None)
    monkeypatch.setattr("twinforge.silence.extract_message_signal", extract)
    r.router.generate = AsyncMock(return_value=AgentResponse(reply_text="合成答复"))
    event = r.simulator.make("已读隔离正文", is_read=True, conversation_type="group", **fields)
    key = event.connector_id, event.conversation_id
    inline = {"role": "self", "text": "随附隔离前文"}
    result = await r.scheduler.inbound(event, context_messages=[inline])
    assert result["status"] == "skipped" and result["reason"] == "READ_STATUS_TRUE"
    assert r.scheduler.pause_for(key)["trigger_mode"] == "owner_read"
    assert await r.simulator.check_read_state(event.conversation_id, {event.message_id})
    assert not r.scheduler.conv_buffer.recent(*key, now_at_ms=now_ms())
    extract.assert_not_called()
    assert not await r.simulator.fetch_history(event.conversation_id)
    assert not any(row["text"] for row in r.simulator.history)
    r.router.generate.assert_not_awaited()

    r.hosting_store.clear_takeover_pauses("simulator")
    await inbound(r, text="下一次例会是几点？", conversation_type="group", sender_id="peer")
    await settle(r)
    r.router.generate.assert_awaited_once()
    request = r.router.generate.await_args.args[0]
    assert not request.conversation_history
    assert event.text not in request.prompt() and inline["text"] not in request.prompt()


async def test_read_takeover_keeps_allowed_context(runtime):
    r = runtime
    r.ws.simulator.reply_policy.message_filter.allowed_senders = ["trusted"]
    result = await inbound(r, text="保留已读前文", sender_id="trusted", sender_type="bot", is_read=True)
    assert result["reason"] == "READ_STATUS_TRUE"
    turns = r.scheduler.conv_buffer.recent("simulator", "demo-dm", now_at_ms=now_ms())
    assert [t.text for t in turns] == ["保留已读前文"]
    assert [e.text for e in await r.simulator.fetch_history("demo-dm")] == ["保留已读前文"]


async def test_filter_privacy_prefix_and_legacy_compat(runtime):
    from twinforge.config import MessageFilterPolicy
    from twinforge.connectors.base import filter_reason

    r = runtime
    event = r.simulator.make("合成消息", sender_display_name="合成助手")
    assert filter_reason(event, r.ws.orchestration, r.audit.hash) == "OFFICIAL_ACCOUNT"
    policy = r.ws.simulator.reply_policy
    policy.message_filter = MessageFilterPolicy(
        ignored_text_patterns=["^sample", "synthetic-body", "x" * 60, "sensitive"],
        ignored_sender_keywords=["synthetic-sender"],
        ignored_message_types=["custom", "other"],
    )
    args = (r.ws.orchestration, r.audit.hash)
    for text in ("before sample", "token=sensitive"):
        assert filter_reason(r.simulator.make(text), *args, connector_policy=policy) is None
    event = r.simulator.make("合成", message_type="custom")
    event.raw_msg_type, event.message_type = "CUSTOM", "text"
    assert filter_reason(event, *args, connector_policy=policy) == "FILTERED_CUSTOM_MESSAGE_TYPE"
    event.raw_msg_type = ""
    event.blocks[0].raw_type = "Other"
    assert filter_reason(event, *args, connector_policy=policy) == "FILTERED_CUSTOM_MESSAGE_TYPE"
    result = await inbound(r, text="x" * 60 + " body")
    assert result["matched_value"] == "x" * 40
    for field, value in (("text", "synthetic-body"), ("sender_id", "synthetic-sender")):
        result = await inbound(r, message_type="untrusted-type", **{field: value})
        trace = r.audit.trace(result["trace_id"])
        assert result["matched_value"] == "[已脱敏]"
        assert value not in str(trace) and "untrusted-type" not in str(trace)


@pytest.mark.parametrize(
    "rule,field,value,pattern",
    [
        ("assistant_keywords", "sender_display_name", "^合成来源", "^合成来源"),
        ("ignored_sender_keywords", "sender_display_name", "^合成来源", "^合成来源"),
        ("ignored_sender_keywords", "sender_id", "^Synthetic-Id", "^synthetic-id"),
        ("ignored_text_patterns", "text", "合成正文", "^合成正文"),
        ("ignored_text_patterns", "text", "^合成正文", "^^合成正文"),
    ],
)
async def test_filter_caret_privacy(runtime, rule, field, value, pattern):
    rules = runtime.ws.simulator.reply_policy.message_filter
    setattr(rules, rule, [pattern])
    result = await inbound(runtime, **{field: value})
    assert result["matched_rule"] == rule and result["matched_value"] == "[已脱敏]"
    trace = runtime.audit.trace(result["trace_id"])
    meta = trace["summary"]["applied_rule"]
    assert meta["matched_value"] == meta["message_filter_match"]["matched_value"] == "[已脱敏]"
    assert pattern not in str(trace)
    assert all(pattern.encode() not in file.read_bytes() for file in runtime.folder.glob("audit*"))
    if rule != "ignored_text_patterns":
        assert (await inbound(runtime, **{field: value[1:]}))["status"] == "pending"


async def test_text_prefix_pattern_equal_to_literal_sender_is_redacted(runtime):
    runtime.ws.simulator.reply_policy.message_filter.ignored_text_patterns = ["^合成前缀"]
    result = await inbound(runtime, text="合成前缀后还有正文", sender_display_name="^合成前缀")
    assert result["reason"] == "FILTERED_CUSTOM_TEXT"
    assert result["matched_value"] == "[已脱敏]"
    assert "^合成前缀" not in str(runtime.audit.trace(result["trace_id"]))


async def test_filtered_messages_cannot_return_through_history(runtime):
    r = runtime
    r.router.generate = AsyncMock(return_value=AgentResponse(reply_text="合成代回"))
    event = r.simulator.make("合成过滤内容", sender_display_name="合成助手")
    assert (await r.ingest_event(event))["reason"] == "FILTERED_ASSISTANT_ACCOUNT"
    r.simulator.fetch_history = AsyncMock(return_value=[event])
    await inbound(r, text="合成问题？")
    await settle(r)
    assert not r.router.generate.await_args.args[0].conversation_history


async def test_history_exclusions_are_scoped_and_bounded(runtime, monkeypatch):
    from twinforge import silence

    monkeypatch.setattr(silence, "_MAX_HISTORY_EXCLUSIONS", 2)
    clock = Mock()
    clock.monotonic.return_value = 100
    monkeypatch.setattr(silence, "time", clock)
    scheduler = runtime.scheduler
    events = [runtime.simulator.make("隔离正文", sender_display_name="合成助手") for _ in range(3)]
    sparse = [e.model_copy(update={"sender_display_name": ""}) for e in events]
    for event in events:
        assert (await scheduler.inbound(event))["reason"] == "FILTERED_ASSISTANT_ACCOUNT"
    assert [scheduler._history_allowed(e) for e in sparse] == [True, False, False]
    for fields in (
        {"workspace_id": "other"},
        {"connector_id": "feishu", "platform": "feishu"},
        {"conversation_id": "other"},
        {"message_id": "other"},
    ):
        assert scheduler._history_allowed(sparse[-1].model_copy(update=fields))
    clock.monotonic.return_value += silence._HISTORY_EXCLUSION_TTL
    assert scheduler._history_allowed(sparse[-1])
    assert not scheduler._history_allowed(events[-1])


@pytest.mark.parametrize("cid", ["dingtalk", "feishu"])
@pytest.mark.parametrize("mode", ["owner_read", "owner_reply"])
@pytest.mark.parametrize("read", [True, False])
async def test_sparse_platform_history_respects_inbound_filters(runtime, cid, mode, read):
    r = runtime
    conn = r.connectors.get(cid)
    r.hosting.bind_connector(cid, "mock", True)
    conn.config.mode = "dws" if cid == "dingtalk" else "cli"
    conn.send_reply = AsyncMock(return_value=DeliveryReceipt(status="SENT"))
    r.router.generate = AsyncMock(return_value=AgentResponse(reply_text="会议定在下午三点。"))
    policy = r.scheduler.connector_policy(cid)
    policy.takeover_detection_mode = mode
    r.ws.orchestration.blocked_sender_hashes = [r.audit.hash("blocked")]
    if cid == "dingtalk":
        parse = conn.parse_dws

        def row(mid, text):
            return {"conversationId": "chat", "msgId": mid, "text": {"content": text}}

        identity = [
            {"senderType": "digitalEmployee"},
            {"senderNick": "合成助手"},
            {"senderId": "blocked"},
        ]
    else:
        parse = conn.parse_cli

        def row(mid, text):
            return {
                "chat_id": "chat",
                "message_id": mid,
                "sender_id": "unknown",
                "content": {"text": text},
            }

        identity = [
            {"sender_type": "digital_employee"},
            {"sender_name": "合成助手"},
            {"sender_id": "blocked"},
        ]

    history = []
    reasons = ["FILTERED_BOT_OR_DIGITAL_EMPLOYEE", "FILTERED_ASSISTANT_ACCOUNT", "BLOCKED_SENDER"]
    for fields, reason in zip(identity, reasons, strict=True):
        sparse = row(reason, "隔离正文" + reason)
        event = parse({**sparse, **fields})
        event.is_read = read
        result = await r.scheduler.inbound(event)
        expected = "READ_STATUS_TRUE" if read and mode == "owner_read" else reason
        assert result["reason"] == expected
        history.append(sparse)
        if cid == "feishu" and reason == "BLOCKED_SENDER":
            # Also exercise omission, in addition to the fallback "unknown" ID.
            history.append({k: v for k, v in sparse.items() if k != "sender_id"})

    # An unseen row still needs its own filter check. Keep the legitimate row.
    history += [{**row("unseen", "隔离正文未推送"), **identity[0]}, row("allowed", "正常历史")]
    if cid == "dingtalk":
        conn._run = AsyncMock(return_value={"messages": history})
    else:
        conn._run_cli = AsyncMock(return_value={"items": history})
    r.hosting_store.clear_takeover_pauses(cid)
    follow = await r.scheduler.inbound(parse(row("next", "会议几点开始？")), window=0.01)
    assert follow["status"] == "pending"
    await settle(r)
    r.router.generate.assert_awaited_once()
    request = r.router.generate.await_args.args[0]
    assert [t["text"] for t in request.conversation_history] == ["正常历史"]
    assert "隔离正文" not in request.prompt()


async def test_wire_filters_precede_routing_and_stay_independent(runtime):
    from twinforge.config import ConnectorReplyPolicyUpdate

    r = runtime
    ding = r.connectors.get("dingtalk")
    feishu = r.connectors.get("feishu")
    wire = {"msgId": "demo", "conversationId": "chat", "senderId": "demo", "msgType": "actionCard"}
    card = ding.parse(wire)
    assert (await r.ingest_event(card))["reason"] == "FILTERED_SYSTEM_OR_FUNCTIONAL"
    await r.update_connector_policy(
        "dingtalk",
        ConnectorReplyPolicyUpdate(
            message_filter={
                "filter_system_and_functional_messages": False,
                "ignored_message_types": ["actionCard"],
            }
        ),
    )
    custom = ding.parse_dws({**wire, "msgId": "custom"})
    assert (await r.ingest_event(custom))["reason"] == "FILTERED_CUSTOM_MESSAGE_TYPE"
    other = feishu.parse_cli(
        {"message_id": "demo", "chat_id": "chat", "sender_id": "demo", "msg_type": "interactive"}
    )
    assert (await r.ingest_event(other))["reason"] == "FILTERED_SYSTEM_OR_FUNCTIONAL"
    human = ding.parse(
        {**wire, "msgId": "normal", "msgType": "text", "text": "合成提问", "robotCode": "receiver"}
    )
    assert (await r.ingest_event(human))["reason"] == "UNBOUND_CONNECTOR"
    assert not r.scheduler.pending
