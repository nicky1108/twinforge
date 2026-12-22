"""Offline contracts for dws v1.0.67. All IDs and messages are synthetic."""

import asyncio
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock, Mock, call

import pytest
from twinforge.config import DingConfig
from twinforge.connectors.base import OutboundMessage, fresh, timestamp
from twinforge.connectors.dingtalk import DingTalkConnector


@pytest.fixture
def dws(monkeypatch):
    monkeypatch.setenv("DING_OWNER_ID", "owner")
    return DingTalkConnector(config=DingConfig(mode="dws", cli_profile="test"))


def incoming(**fields):
    return {
        "type": "user_im_message_receive_o2o_all",
        "event_id": "event",
        "conversation_id": "chat",
        "message_id": "msg",
        "sender_open_dingtalk_id": "guest",
        "content": "你好",
        "event_time": 1797819630123,
        "create_time": "2026-12-21 10:20:30",
        "timestamp": 1797819630999,
        **fields,
    }


def cli_process(output, code=0):
    proc = Mock(returncode=code, wait=AsyncMock(return_value=code))
    proc.stdout.read = AsyncMock(side_effect=[output, b""])
    proc.stderr.read = AsyncMock(return_value=b"")
    return proc


@pytest.mark.parametrize(
    "result,expected",
    [
        ({"deliveryStatus": "delivered", "openMessageId": "out"}, "SENT"),
        ({"deliveryStatus": "unknown", "openMessageId": "out"}, "DELIVERY_UNKNOWN"),
        ({"deliveryStatus": "unknown", "messageId": "out"}, "DELIVERY_UNKNOWN"),
        ({"messageId": "out"}, "DELIVERY_UNKNOWN"),
        ({"deliveryStatus": "pending", "messageId": "out"}, "DELIVERY_UNKNOWN"),
        ({"deliveryStatus": "failed", "messageId": "out"}, "FAILED"),
    ],
)
async def test_reply_argv_and_receipt(dws, monkeypatch, result, expected):
    proc = cli_process(json.dumps(result).encode())
    execute = AsyncMock(return_value=proc)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", execute)
    message = OutboundMessage(
        event=dws.parse_dws(incoming()), text="回复 一\n二", idempotency_key="key"
    )
    assert (await dws.send_reply(message)).status == expected
    execute.assert_awaited_once()
    assert execute.await_args.args == (
        "dws",
        "--profile",
        "test",
        "chat",
        "+messages-reply",
        "--as",
        "user",
        "--message-id",
        "msg",
        "--content",
        message.text,
        "--idempotency-key",
        "key",
        "--wait-delivery",
        "--yes",
        "-f",
        "json",
    )
    assert execute.await_args.kwargs["env"]["HOME"] == os.environ["HOME"]


@pytest.mark.parametrize(
    "value,expected",
    [
        (1797819630, 1797819630000),
        ("1797819630", 1797819630000),
        (1797819630123, 1797819630123),
        ("1797819630123", 1797819630123),
        ("2026-12-21 10:20:30", 1797819630000),
        ("2026-12-21T02:20:30.123Z", 1797819630123),
        ("2026-12-21T10:20:30.123+08:00", 1797819630123),
        ("2026-12-20T21:20:30.123-05:00", 1797819630123),
    ],
)
def test_timestamp(value, expected):
    assert timestamp(value) == expected


@pytest.mark.parametrize("bad", [None, "", "not a date", "2026-02-30 10:00:00", "9" * 5000])
def test_bad_time_falls_back_only_for_events(monkeypatch, bad):
    monkeypatch.setattr("twinforge.connectors.base.now_ms", lambda: 1797819630123)
    assert timestamp(bad) == 1797819630123
    assert not fresh(bad)


@pytest.mark.parametrize("kind", ["user_im_message_receive_o2o_all", "user_im_message_receive_at"])
def test_flat_event_time_precedence(dws, kind):
    event = incoming(type=kind)
    assert dws.parse_dws(json.dumps(event)).occurred_at_ms == 1797819630123
    del event["event_time"]
    assert dws.parse_dws(event).occurred_at_ms == 1797819630000
    event["create_time"] = "bad time"
    assert dws.parse_dws(event).occurred_at_ms == 1797819630999
    event.update(event_time="invalid", createTime="2026-12-21T02:20:30.125Z")
    assert dws.parse_dws(event).occurred_at_ms == 1797819630125


async def test_history_uses_create_time_for_owner_takeover(dws):
    event = dws.parse_dws(incoming())
    owner = {"messageId": "other", "conversationId": "chat", "senderId": "owner", "text": "已处理"}
    dws._run = AsyncMock(return_value={"messages": [{**owner, "createTime": "2026-12-21 10:20:31"}]})
    assert await dws.takeover([event]) == "OWNER_REPLIED"
    dws._run.assert_awaited_once_with(
        "+chat-messages", "--open-dingtalk-id", "guest", "--limit", "15", "--no-reactions"
    )
    history = await dws.history_for([event])
    assert history[0].occurred_at_ms == 1797819631000


@pytest.mark.parametrize(
    "snapshot,read",
    [
        ({"conversations": [{"conversationId": "chat", "name": "示例"}]}, False),
        ({"conversations": [{"conversationId": "chat", "unread": 2}]}, False),
        ({"conversations": [{"conversationId": "chat", "unread": 0}]}, True),
        ({"conversations": [{"conversationId": "chat", "unread": "0"}]}, True),
        ({"conversations": [{"conversationId": "chat", "unreadCount": 0}]}, True),
        ({"result": {"conversations": [{"openConversationId": "chat", "unreadPoint": 1}]}}, False),
        ({"conversations": [{"conversationId": "other", "name": "示例"}]}, True),
        ({"conversations": []}, True),
        ({"success": True, "result": {"conversations": []}}, True),
        ({"conversations": [{"conversationId": "chat", "unread": False}]}, False),
        ({"conversations": [{"name": "示例"}]}, False),
        ({"conversations": None}, False),
        ({"conversations": [], "hasMore": True}, False),
        ({"conversations": [], "complete": False}, False),
        ({"conversations": [], "truncated": True}, False),
        ({"conversations": [], "failedCount": 1}, False),
        ({"conversations": [], "success": False}, False),
        ({"success": False, "result": {"conversations": []}}, False),
        ({"conversations": [{"conversationId": str(i)} for i in range(100)]}, False),
        ({}, False),
        (None, False),
    ],
)
async def test_read_state_from_unread_chats(dws, snapshot, read):
    dws._run = AsyncMock(return_value=snapshot)
    assert dws.capabilities().supports_read_status
    assert await dws.check_read_state("chat", {"msg"}) is read
    dws._run.assert_awaited_once_with("+unread-chats", "--count", "100")


@pytest.mark.parametrize("error", [RuntimeError, TimeoutError, FileNotFoundError, ValueError])
async def test_unread_failure_preserves_signals(dws, error):
    dws._run = AsyncMock(side_effect=error)
    read = dws.parse_dws(incoming(readStatus="READ"))
    dws.observe(read)
    assert await dws.check_read_state("chat", {"msg"})
    dws._run.assert_not_awaited()
    assert not await dws.check_read_state("chat", {"other"})
    assert not await dws.check_read_state("other", {"msg"})


@pytest.mark.parametrize("code,output", [(1, b'{"conversations":[]}'), (0, b"bad json"), (0, b"[]")])
async def test_bad_cli_response_is_not_a_read(dws, monkeypatch, code, output):
    proc = cli_process(output, code)
    execute = AsyncMock(return_value=proc)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", execute)
    assert not await dws.check_read_state("chat", {"msg"})
    execute.assert_awaited_once()
    assert execute.await_args.args == (
        "dws",
        "--profile",
        "test",
        "chat",
        "+unread-chats",
        "--count",
        "100",
        "-f",
        "json",
    )
    assert execute.await_args.kwargs["env"]["HOME"] == os.environ["HOME"]


async def test_webhook_has_no_remote_read_status():
    webhook = DingTalkConnector(config=DingConfig(mode="webhook"))
    webhook._run = AsyncMock()
    assert not webhook.capabilities().supports_read_status
    assert not await webhook.check_read_state("chat", {"msg"})
    webhook._run.assert_not_awaited()


async def test_recent_message_waits_for_unread_list_to_catch_up(dws, monkeypatch):
    recent = dws.parse_dws(incoming())
    older = dws.parse_dws(incoming(message_id="older", event_time=recent.occurred_at_ms - 30000))
    dws.fetch_history = AsyncMock(return_value=[])
    dws._run = AsyncMock(return_value={"conversations": []})
    monkeypatch.setattr("twinforge.connectors.base.now_ms", lambda: recent.occurred_at_ms + 1999)
    assert await dws.takeover([recent, older]) is None
    dws._run.assert_not_awaited()
    monkeypatch.setattr("twinforge.connectors.base.now_ms", lambda: recent.occurred_at_ms + 2000)
    assert await dws.takeover([older, recent]) == "READ_STATUS_TRUE"


async def test_explicit_receipt_bypasses_unread_delay(dws, monkeypatch):
    event = dws.parse_dws(incoming())
    dws.observe(dws.parse_dws(incoming(readStatus="READ")))
    dws.fetch_history = AsyncMock(return_value=[])
    dws._run = AsyncMock()
    monkeypatch.setattr("twinforge.connectors.base.now_ms", lambda: event.occurred_at_ms)
    assert await dws.takeover([event]) == "READ_STATUS_TRUE"
    dws._run.assert_not_awaited()


def test_peer_reading_owner_message_is_not_owner_takeover(dws):
    peer_read = {
        "type": "user_im_message_read_o2o",
        "event_id": "read",
        "event_time": 1797819630123,
        "conversation_id": "chat",
        "message_id": "msg",
        "sender_open_dingtalk_id": "owner",
        "reader_open_dingtalk_id": "guest",
        "read_time": "2026-12-21 10:20:30",
    }
    assert dws.parse_dws(peer_read) is None


async def test_unread_to_read_aborts_before_reply(runtime, monkeypatch):
    runtime.hosting.bind_connector("dingtalk", "mock")
    monkeypatch.setenv("DING_OWNER_ID", "owner")
    conn = runtime.connectors.get("dingtalk")
    conn.config.mode = "dws"
    event = conn.parse_dws(incoming())
    monkeypatch.setattr("twinforge.connectors.base.now_ms", lambda: event.occurred_at_ms + 30000)
    history = {
        "messages": [
            {
                "messageId": "msg",
                "senderId": "guest",
                "text": "你好",
                "createTime": "2026-12-21 10:20:30",
            }
        ]
    }
    unread = {"conversations": [{"conversationId": "chat", "name": "示例"}]}
    conn._run = AsyncMock(side_effect=[history, unread, history, {"conversations": []}])
    conn.send_reply = AsyncMock()
    await runtime.scheduler.inbound(event, window=0.01)
    await asyncio.gather(*runtime.scheduler.tasks)
    check = call("+unread-chats", "--count", "100")
    assert conn._run.await_args_list[1::2] == [check, check]
    decision = runtime.audit.recent()["decisions"][0]
    assert decision["stage"] == "silence_expire"
    assert decision["reason_code"] == "READ_STATUS_TRUE"
    conn.send_reply.assert_not_awaited()


@pytest.mark.parametrize(
    "profile", ["has space", 'bad"quote', "bad;id", "a\nb", "sk-" + "x" * 16, "token:private"]
)
def test_profile_validation(profile):
    assert DingConfig(cli_profile="corp123:user456").cli_profile == "corp123:user456"
    with pytest.raises(ValueError):
        DingConfig(cli_profile=profile)


async def test_history_and_download_contract(dws, tmp_path, monkeypatch):
    binary = Path.home() / ".local/bin/dws"
    binary.parent.mkdir(parents=True)
    binary.touch(mode=0o700)
    execute = AsyncMock(
        side_effect=[
            cli_process(b'{"messages":[]}'),
            cli_process(b'{"messages":[]}'),
            cli_process(b"{}"),
        ]
    )
    monkeypatch.setattr(asyncio, "create_subprocess_exec", execute)
    await dws.fetch_history("chat", peer="guest")
    await dws.fetch_history("chat", limit=4)
    event = dws.parse_dws(incoming(message_type="image", media_id="pic"))
    path = tmp_path / "downloads" / "image"
    path.parent.mkdir()
    path.touch()
    assert await dws.download_media(event, event.blocks[0], tmp_path) == path
    prefix = (str(binary), "--profile", "test", "chat")
    assert [c.args for c in execute.await_args_list] == [
        (
            *prefix,
            "+chat-messages",
            "--open-dingtalk-id",
            "guest",
            "--limit",
            "15",
            "--no-reactions",
            "-f",
            "json",
        ),
        (*prefix, "+chat-messages", "--group", "chat", "--limit", "4", "--no-reactions", "-f", "json"),
        (
            *prefix,
            "+messages-resource-download",
            "--type",
            "mediaId",
            "--resource-id",
            "pic",
            "--message-id",
            "msg",
            "--open-conversation-id",
            "chat",
            "--output",
            "./downloads/",
            "-f",
            "json",
        ),
    ]
    assert execute.await_args.kwargs["cwd"] == tmp_path
    assert all(c.kwargs["env"]["HOME"] == str(tmp_path) for c in execute.await_args_list)
