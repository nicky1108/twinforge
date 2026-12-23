"""Offline dws v1.0.70 contract. No CLI process is started."""

from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from twinforge.config import DingConfig
from twinforge.connectors.dingtalk import DingTalkConnector
from twinforge.reply_plugins.base import _mint_action


@pytest.fixture
def transport():
    conn = DingTalkConnector(config=DingConfig(enabled=True, mode="dws", internal=True))
    event = conn.parse_dws(
        {
            "conversationId": "room",
            "messageId": "inbound",
            "senderOpenDingTalkId": "alice",
            "msgType": "text",
            "text": "demo",
        }
    )
    conn._run = AsyncMock(return_value={"deliveryStatus": "sent", "openMessageId": "receipt"})
    return conn, event


async def test_forward_contract_and_bound_reference(transport):
    conn, event = transport
    action = _mint_action(event, "forward_message", "action1", "file1")
    assert (await conn.send_action(action)).remote_message_id == "receipt"
    conn._run.assert_awaited_once_with(
        "message",
        "forward",
        "--src-conversation-id",
        "room",
        "--message-id",
        "file1",
        "--dest-conversation-id",
        "room",
        "--uuid",
        "action1",
    )
    with pytest.raises(ValueError):
        await conn.send_action(
            replace(action, event=event.model_copy(update={"conversation_id": "other"}))
        )
    with pytest.raises(ValueError):
        await conn.send_action(replace(action, resource_ref="untrusted"))
    conn.config.mode = "webhook"
    assert (await conn.send_action(action)).status == "FAILED"
    assert not conn.capabilities().supports_forward_message
    assert conn._run.await_count == 1


async def test_emotion_contract_unknown_and_list(transport):
    conn, event = transport
    conn._run.return_value = {"openMessageId": "receipt"}
    action = _mint_action(event, "emotion", "action2", "media", "cheer")
    assert (await conn.send_action(action)).status == "DELIVERY_UNKNOWN"
    conn._run.assert_awaited_once_with(
        "emotion",
        "send",
        "--media-id",
        "media",
        "--emotion-id",
        "cheer",
        "--open-dingtalk-id",
        "alice",
        "--uuid",
        "action2",
    )
    conn._run.return_value = {
        "emotions": [{"mediaId": "media", "emotionId": "cheer", "extra": "ignored"}]
    }
    assert await conn.list_emotions() == [{"media_id": "media", "emotion_id": "cheer"}]
    conn._run.assert_awaited_with("emotion", "list")
    conn._run.side_effect = TimeoutError
    assert (await conn.send_action(action)).status == "DELIVERY_UNKNOWN"
    assert conn._run.await_count == 3


async def test_history_search_projects_metadata_only(transport):
    conn, _ = transport
    conn.connected = True
    conn._run.return_value = {
        "messages": [
            {
                "sender_open_dingtalk_id": "alice",
                "conversation_id": "room",
                "message_id": "sample",
                "message_type": "file",
                "fileName": "Overview.pdf",
                "createTime": 123,
                "text": "unrelated body",
                "content": "unrelated attachment",
            },
            {"senderUserId": "bob"},
        ]
    }
    row, other = await conn.sent_material_metadata("room", "alice", 100, 200)
    conn._run.assert_awaited_once_with(
        "message",
        "search-advanced",
        "--sender-ids",
        "alice",
        "--conversation-ids",
        "room",
        "--start",
        "100",
        "--end",
        "200",
        "--page-all",
        timeout=30,
    )
    assert row["senderOpenDingTalkId"] == "alice" and row["fileName"] == "Overview.pdf"
    assert "text" not in row and "content" not in row and not other["senderOpenDingTalkId"]
