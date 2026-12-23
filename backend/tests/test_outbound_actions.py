import asyncio
from unittest.mock import AsyncMock

import pytest
from twinforge.agents import AgentResponse
from twinforge.connectors.base import DeliveryReceipt


@pytest.mark.parametrize(
    ("first", "second", "overall", "statuses"),
    [
        ("SENT", "SENT", "SENT", ["SENT", "SENT"]),
        ("SENT", "FAILED", "PARTIAL", ["SENT", "FAILED"]),
        ("SENT", "DELIVERY_UNKNOWN", "DELIVERY_UNKNOWN", ["SENT", "DELIVERY_UNKNOWN"]),
        ("DELIVERY_UNKNOWN", "SENT", "DELIVERY_UNKNOWN", ["DELIVERY_UNKNOWN", "CANCELLED"]),
        ("FAILED", "SENT", "FAILED", ["FAILED", "CANCELLED"]),
    ],
)
async def test_order_idempotency_and_receipts(runtime, first, second, overall, statuses):
    r = runtime
    await r.update_reply_plugin("material_forward", {"enabled": True, "mode": "live"})
    r.simulator.send_reply = AsyncMock(return_value=DeliveryReceipt(status=first))
    r.simulator.media_outcome = second
    event = r.simulator.make("产品使用手册发我一下")
    await r.scheduler.inbound(event, window=0.001)
    await asyncio.gather(*r.scheduler.tasks)
    assert (await r.ingest_event(event))["status"] == "duplicate"
    (result,) = r.audit.rows("SELECT * FROM outbound")
    assert result["delivery_status"] == overall
    actions = r.audit.rows("SELECT * FROM outbound_actions ORDER BY position")
    assert [a["kind"] for a in actions] == ["text", "forward_message"]
    assert [a["status"] for a in actions] == statuses
    assert len({a["idempotency_key"] for a in actions}) == 2
    assert not r.audit.actions.begin(actions[0]["idempotency_key"])
    if second == first == "SENT":
        echo = r.simulator.make(action="reply", message_id=r.simulator.history[-1]["message_id"])
        assert (await r.ingest_event(echo))["reason"] == "SELF_LOOP"


@pytest.mark.parametrize("change", ["takeover", "revoke", "disable", "recall"])
async def test_mid_delivery_cancel(runtime, change):
    r = runtime
    await r.update_reply_plugin("material_forward", {"enabled": True, "mode": "live"})
    send = r.simulator.send_reply

    async def interrupt(msg):
        receipt = await send(msg)
        if change == "revoke":
            r.simulator.material_access = False
        elif change == "disable":
            await r.update_reply_plugin("material_forward", {"enabled": False})
        else:
            await r.ingest_event(
                r.simulator.make("收到", action="reply" if change == "takeover" else "recall")
            )
        return receipt

    r.simulator.send_reply = interrupt
    await r.scheduler.inbound(r.simulator.make("把产品使用手册发我"), window=0.001)
    await asyncio.gather(*r.scheduler.tasks)
    assert r.audit.rows("SELECT status FROM outbound_actions ORDER BY position") == [
        {"status": "SENT"},
        {"status": "CANCELLED"},
    ]
    assert not r.scheduler.sending


@pytest.mark.parametrize(
    ("badge", "outcome", "texts"),
    [(True, "FAILED", 1), (False, "FAILED", 1), (False, "SENT", 0), (False, "DELIVERY_UNKNOWN", 0)],
)
async def test_gif_text_fallback(runtime, badge, outcome, texts):
    r = runtime
    r.ws.simulator.reply_policy.reply_badge_enabled = badge
    await r.update_reply_plugin(
        "gif_reply", {"enabled": True, "mode": "live", "options": {"probability": 1}}
    )
    r.router.generate = AsyncMock(return_value=AgentResponse(reply_text="好嘞"))
    r.simulator.media_outcome = outcome
    await r.scheduler.inbound(r.simulator.make("哈哈"), window=0.001)
    await asyncio.gather(*r.scheduler.tasks)
    assert sum(row["role"] == "assistant" and bool(row["text"]) for row in r.simulator.history) == texts
    assert r.audit.rows("SELECT kind FROM outbound_actions ORDER BY position")[0]["kind"] == (
        "text" if badge else "emotion"
    )


async def test_media_uuid_detects_owner_echo_before_receipt(runtime):
    r = runtime
    await r.update_reply_plugin("material_forward", {"enabled": True, "mode": "live"})
    outcomes = []

    async def echo(action):
        e = r.simulator.make(action="reply", message_id="outgoing")
        e.outbound_uuid = action.idempotency_key
        outcomes.append((await r.ingest_event(e))["reason"])
        return DeliveryReceipt(status="SENT", remote_message_id=e.message_id)

    r.simulator.send_action = echo
    await r.scheduler.inbound(r.simulator.make("发我产品使用手册"), window=0.001)
    await asyncio.gather(*r.scheduler.tasks)
    assert outcomes == ["SELF_LOOP"]
    assert not r.scheduler.pause_for(("simulator", "demo-dm"))
