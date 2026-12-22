import asyncio
from unittest.mock import AsyncMock

import pytest
from twinforge.agents import AgentResponse
from twinforge.connectors.base import BADGE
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
    assert (await r.scheduler.inbound(bot))["reason"] == "OFFICIAL_ACCOUNT"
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
