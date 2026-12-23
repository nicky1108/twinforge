import base64
import hashlib
import hmac
import json
import secrets
import time
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from twinforge.config import DingConfig, FeishuConfig, Policy, WorkHours
from twinforge.connectors.base import OutboundMessage, filter_reason
from twinforge.connectors.dingtalk import DingTalkConnector
from twinforge.connectors.feishu import FeishuConnector


def feishu_payload():
    return {
        "schema": "2.0",
        "header": {"event_id": "e", "event_type": "im.message.receive_v1"},
        "event": {
            "sender": {"sender_type": "user", "sender_id": {"open_id": "guest"}},
            "message": {
                "message_type": "text",
                "message_id": "message",
                "chat_id": "group",
                "chat_type": "group",
                "content": json.dumps({"text": "测试"}),
                "mentions": [{"id": {"open_id": "bot"}}],
            },
        },
    }


def ding_payload():
    return {
        "conversationId": "demo",
        "msgId": "message",
        "senderStaffId": "person",
        "conversationType": "2",
        "isInAtList": True,
        "text": {"content": "你好"},
    }


def test_dws_and_webhook(monkeypatch):
    secret = secrets.token_urlsafe()
    monkeypatch.setenv("DING_APP_SECRET", secret)
    monkeypatch.setenv("DING_OWNER_ID", "me")
    conn = DingTalkConnector()
    ts = str(int(time.time() * 1000))
    signature = base64.b64encode(
        hmac.digest(secret.encode(), (ts + "\n" + secret).encode(), "sha256")
    ).decode()
    assert conn.verify_signature(ts, signature)
    assert not conn.verify_signature(ts, signature + "a")
    assert not conn.verify_signature("0", signature)
    event = conn.parse(ding_payload())
    assert event.is_mention_owner and event.conversation_type == "group"
    data = {
        "type": "user_im_message_receive_o2o_all",
        "event_id": "evt",
        "message_id": "m",
        "sender_open_dingtalk_id": "me",
        "sender": "示例",
        "content": "正文",
        "conversation_id": "chat",
        "quoted_message": {"content": "引文"},
        "forward_messages": [{"content": "转发内容"}],
    }
    event = conn.parse_dws(json.dumps(data))
    assert event.text == "正文\n[引用] 引文\n[转发] 转发内容"
    assert event.is_from_owner and event.event_id == "evt"
    group = conn.parse({**data, "type": "user_im_message_receive_at"})
    assert group.conversation_type == "group" and group.is_mention_owner
    assert conn.parse({**data, "type": "message_read"}).event_kind == "read_receipt"


async def test_dws_history_and_send(monkeypatch):
    monkeypatch.setenv("DING_OWNER_ID", "me")
    conn = DingTalkConnector(config=DingConfig(mode="dws"))
    event = conn.parse(ding_payload())
    conn._run = AsyncMock(
        side_effect=[
            {"messages": [{**ding_payload(), "readStatus": "READ"}]},
            {"deliveryStatus": "SENT"},
        ]
    )
    assert await conn.takeover([event]) == "READ_STATUS_TRUE"
    with pytest.raises(ValueError):
        await conn.fetch_history("chat", mark_as_read=True)
    receipt = await conn.send_reply(OutboundMessage(event=event, text="text", idempotency_key="demo"))
    assert receipt.status == "SENT"
    assert "--idempotency-key" in conn._run.await_args.args


def test_verification_token_and_signature(monkeypatch):
    secret = secrets.token_urlsafe()
    monkeypatch.setenv("FEISHU_VERIFICATION_TOKEN", secret)
    monkeypatch.setenv("FEISHU_BOT_ID", "bot")
    conn = FeishuConnector()
    assert conn.webhook(
        {}, json.dumps({"type": "url_verification", "token": secret, "challenge": "value"}).encode()
    ) == {"challenge": "value"}
    with pytest.raises(PermissionError):
        conn.webhook({}, b'{"type":"url_verification","challenge":"fail"}')
    payload = feishu_payload()
    payload["header"]["token"] = secret
    event = conn.webhook({}, json.dumps(payload).encode())
    assert event.is_mention_owner and event.text == "测试"
    assert not conn.capabilities().supports_read_status
    monkeypatch.setenv("SIGN_KEY", secrets.token_hex())
    signed = FeishuConnector(config=FeishuConfig(signing_secret_ref="${SIGN_KEY}"))
    ts = str(int(time.time()))
    body = json.dumps(payload).encode()
    signature = hashlib.sha256(
        (ts + "abc" + signed.config.get("signing_secret")).encode() + body
    ).hexdigest()
    headers = {
        "x-lark-request-timestamp": ts,
        "x-lark-request-nonce": "abc",
        "x-lark-signature": signature,
    }
    assert signed.webhook(headers, body).message_id == "message"
    with pytest.raises(PermissionError):
        signed.webhook(headers, body + b" ")
    payload["header"]["event_type"] = "im.message.recalled_v1"
    payload["event"] = {"message_id": "m", "chat_id": "chat"}
    assert conn.parse(payload).event_kind == "message_recalled"


@pytest.mark.parametrize("platform", ["dingtalk", "feishu"])
async def test_platform_delivery(platform, monkeypatch):
    secret = secrets.token_urlsafe()
    monkeypatch.setenv("FEISHU_ACCESS_TOKEN", secret)
    monkeypatch.setenv("DING_ACCESS_TOKEN", secret)
    monkeypatch.setenv("DING_ROBOT_CODE", "testbot")
    response = MagicMock(is_success=True)
    response.json.return_value = {"code": 0, "processQueryKey": "ok"}
    send = AsyncMock(return_value=response)
    monkeypatch.setattr(httpx.AsyncClient, "post", send)
    conn = FeishuConnector() if platform == "feishu" else DingTalkConnector()
    e = conn.parse(feishu_payload() if platform == "feishu" else ding_payload())
    msg = OutboundMessage(event=e, text="本文", idempotency_key="key")
    assert (await conn.send_reply(msg)).status == "SENT"
    assert secret in str(send.await_args.kwargs["headers"])
    assert send.await_count == 1
    assert send.await_args.args[0].endswith("/reply" if platform == "feishu" else "/groupMessages/send")


def test_work_hours_and_holidays():
    hours = WorkHours(timezone="UTC", windows=[{"days": ["mon"], "start": "22:00", "end": "02:00"}])
    assert hours.active(datetime.fromisoformat("2026-01-05T23:15:00+00:00"))
    assert hours.active(datetime.fromisoformat("2026-01-06T01:15:00+00:00"))
    assert not hours.active(datetime.fromisoformat("2026-01-06T02:15:00+00:00"))
    hours.holidays = ["2026-01-05"]
    assert not hours.active(datetime.fromisoformat("2026-01-05T23:15:00+00:00"))


@pytest.mark.parametrize("mode", ["webhook", "dws"])
@pytest.mark.parametrize(
    ("raw", "normal"),
    [
        ("actionCard", "action_card"),
        ("interactiveCard", "card"),
        ("feedCard", "card"),
        ("oa", "oa"),
        ("workNotice", "work_notice"),
        ("system", "system"),
    ],
)
def test_ding_message_attributes(mode, raw, normal):
    conn = DingTalkConnector(config=DingConfig(mode=mode))
    parse = conn.parse_dws if mode == "dws" else conn.parse
    human = parse({**ding_payload(), "robotCode": "receiver", "senderType": "user", "isRobot": "false"})
    assert human.sender_type == "user" and not human.is_bot and not human.is_system_message
    msg = parse({"data": {**ding_payload(), "senderRole": "digitalEmployee", "msgType": raw}})
    assert msg.sender_type == "digital_employee" and msg.is_digital_employee
    assert msg.raw_msg_type == raw and msg.message_type == normal and msg.is_system_message
    assert parse({**ding_payload(), "userType": "robot"}).is_bot
    assert parse({**ding_payload(), "sender_type": "app"}).is_bot
    for key in ("isDigitalEmployee", "is_digital_employee"):
        assert parse({**ding_payload(), key: True}).is_digital_employee
    for key in ("isSystem", "is_system"):
        assert parse({**ding_payload(), key: 1}).is_system_message
    assert len(parse({**ding_payload(), "msgtype": "a" * 80}).raw_msg_type) == 64


@pytest.mark.parametrize("mode", ["webhook", "dws"])
@pytest.mark.parametrize(
    "fields,kind,reason",
    [
        (
            {"senderType": "user", "senderRole": "digitalEmployee"},
            "digital_employee",
            "BOT_OR_DIGITAL_EMPLOYEE",
        ),
        (
            {"senderType": "unknown", "senderRole": "digitalEmployee"},
            "digital_employee",
            "BOT_OR_DIGITAL_EMPLOYEE",
        ),
        ({"userType": "user", "sender_role": "assistant"}, "assistant", "ASSISTANT_ACCOUNT"),
        ({"senderType": "user", "senderRole": "assistant"}, "assistant", "ASSISTANT_ACCOUNT"),
        ({"sender_type": "user", "userType": "robot"}, "bot", "BOT_OR_DIGITAL_EMPLOYEE"),
        ({"senderType": "user", "sender_type": "app"}, "app", "BOT_OR_DIGITAL_EMPLOYEE"),
        ({"senderType": "user", "senderRole": "system"}, "system", "SYSTEM_OR_FUNCTIONAL"),
        ({"senderType": "user", "isAssistant": True}, "assistant", "ASSISTANT_ACCOUNT"),
        ({"senderType": "user", "isBot": "true"}, "bot", "BOT_OR_DIGITAL_EMPLOYEE"),
        (
            {"senderType": "user", "isDigitalEmployee": True},
            "digital_employee",
            "BOT_OR_DIGITAL_EMPLOYEE",
        ),
        ({"senderType": "user", "sender": {"role": "assistant"}}, "assistant", "ASSISTANT_ACCOUNT"),
        (
            {"senderType": "user", "sender": "guest", "senderNick": "合成助手"},
            "user",
            "ASSISTANT_ACCOUNT",
        ),
    ],
)
def test_ding_sender_fields_do_not_mask_roles(mode, fields, kind, reason):
    conn = DingTalkConnector(config=DingConfig(mode=mode))
    parse = conn.parse_dws if mode == "dws" else conn.parse
    event = parse({**ding_payload(), **fields})
    assert event.sender_type == kind
    assert (
        filter_reason(event, Policy(), str, connector_policy=conn.config.reply_policy)
        == "FILTERED_" + reason
    )


def test_sender_flags_survive_conflicting_envelopes_and_rule_switches():
    conn = DingTalkConnector()
    event = conn.parse(
        {
            "isRobot": True,
            "senderType": "assistant",
            "data": {**ding_payload(), "senderType": "user", "isRobot": False, "isSystem": 1},
        }
    )
    policy = conn.config.reply_policy
    rules = policy.message_filter
    assert (
        filter_reason(event, Policy(), str, connector_policy=policy)
        == "FILTERED_BOT_OR_DIGITAL_EMPLOYEE"
    )
    rules.filter_bots_and_digital_employees = False
    assert (
        filter_reason(event, Policy(), str, connector_policy=policy) == "FILTERED_SYSTEM_OR_FUNCTIONAL"
    )
    rules.filter_system_and_functional_messages = False
    assert filter_reason(event, Policy(), str, connector_policy=policy) == "FILTERED_ASSISTANT_ACCOUNT"
    rules.filter_assistant_accounts = False
    assert filter_reason(event, Policy(), str, connector_policy=policy) is None


async def feishu_messages(monkeypatch, outer, inner, typ="text"):
    monkeypatch.setenv("FEISHU_OWNER_ID", "self")
    payload = feishu_payload()
    event = payload["event"]
    event.update(outer)
    event["sender"].update(inner)
    event["message"]["message_type"] = typ
    row = {**event["message"], **outer, "sender": {"id": "guest", **inner}, "create_time": "1"}
    row["msg_type"] = row.pop("message_type")
    conn = FeishuConnector()
    cli = FeishuConnector(config=FeishuConfig(mode="cli"))
    cli._run_cli = AsyncMock(return_value={"items": [row]})
    conn._auth = AsyncMock(return_value={})
    monkeypatch.setattr(
        httpx.AsyncClient,
        "get",
        AsyncMock(return_value=httpx.Response(200, json={"data": {"items": [row]}})),
    )
    return [
        conn.parse(payload),
        cli.parse_cli(row),
        *(await cli.fetch_history("group")),
        *(await conn.fetch_history("group")),
    ]


@pytest.mark.parametrize(
    "outer,inner,kind",
    [
        ({"sender_type": "assistant"}, {"sender_type": "user"}, "assistant"),
        ({"sender_type": "user"}, {"sender_type": "digital_employee"}, "digital_employee"),
        ({"sender_type": "unknown"}, {"sender_role": "app"}, "app"),
        ({"sender_type": "user"}, {"role": "assistant"}, "assistant"),
        ({"is_system": True}, {"sender_type": "user"}, "system"),
        ({"sender_type": "user"}, {"is_bot": True}, "bot"),
    ],
)
async def test_feishu_sender_fields_do_not_mask_roles(monkeypatch, outer, inner, kind):
    messages = await feishu_messages(monkeypatch, outer, inner)
    assert len(messages) == 4
    for message in messages:
        assert message.sender_type == kind
        reason = filter_reason(message, Policy(), str, connector_policy=FeishuConfig().reply_policy)
        assert reason.startswith("FILTERED_")


@pytest.mark.parametrize("kind", ["app", "bot", "user", "system"])
@pytest.mark.parametrize("typ", ["interactive", "system", "card", "text"])
async def test_feishu_message_attributes(kind, typ, monkeypatch):
    for e in await feishu_messages(monkeypatch, {}, {"sender_type": kind}, typ):
        assert e.sender_type == kind and e.message_type == typ and e.raw_msg_type == typ
        assert e.is_bot == (kind in ("app", "bot"))
        assert e.is_system_message == (kind == "system" or typ != "text")
