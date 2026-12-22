"""Offline connector policy, takeover and migration contracts."""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest
import yaml
from twinforge.config import ConnectorReplyPolicyUpdate, Settings
from twinforge.connectors.base import DeliveryReceipt
from twinforge.runtime import Runtime
from twinforge.storage import now_ms

SIM = "/api/connectors/simulator"
RULE = SIM + "/reply-policy"
PAUSES = SIM + "/pauses"
OLD = "/api/orchestration/reply-badge"
CHANNELS = ("dingtalk", "feishu", "simulator")


def simulate(client, action="inbound", **kwargs):
    return (
        client.post("/api/simulator/" + action, json={"text": "合成测试", **kwargs})
        .raise_for_status()
        .json()
    )


@pytest.mark.parametrize(
    "old",
    [
        {"ai_disclosure_badge": "【旧标签】"},
        {
            "reply_badge_text": "【旧标签】",
            "reply_badge_enabled": False,
            "legacy_reply_badges": ["【更早】"],
        },
    ],
)
def test_legacy_yaml_only_fills_missing_platforms(old):
    settings = Settings()
    path = settings.directory("default") / "workspace.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "orchestration": {"silence_window_sec": 43, **old},
                "simulator_window_sec": 9,
                "dingtalk": {"mode": "dws"},
                "feishu": {"reply_policy": {"reply_badge_text": "【本地】"}},
            }
        )
    )
    ws = settings.load()
    for cid, seconds in [("dingtalk", 43), ("simulator", 9)]:
        p = getattr(ws, cid).reply_policy
        assert p.silence_seconds == seconds and p.takeover_detection_mode == "owner_read"
        assert p.reply_badge_text == "【旧标签】"
        assert p.reply_badge_enabled == old.get("reply_badge_enabled", True)
        assert p.legacy_reply_badges == old.get("legacy_reply_badges", [])
    assert ws.feishu.reply_policy.reply_badge_text == "【本地】"
    assert ws.feishu.reply_policy.silence_seconds == 30
    assert ws.feishu.reply_policy.takeover_detection_mode == "owner_reply"
    settings.save(ws)
    saved = path.read_bytes()
    settings.save(settings.load())
    assert path.read_bytes() == saved
    assert all("reply_policy" in yaml.safe_load(saved)[c] for c in CHANNELS)


def test_independent_updates_legacy_broadcast_and_ws(client):
    original = {item["id"]: item["reply_policy"] for item in client.get("/api/connectors").json()}
    assert original["simulator"]["takeover_pause_seconds"] == 300
    assert original["dingtalk"]["takeover_pause_seconds"] == 1800
    with client.websocket_connect("/ws/events") as ws:
        assert ws.receive_json()["type"] == "connected"
        changed = client.patch(
            RULE, json={"silence_seconds": 22, "reply_badge_text": "【测试】"}
        ).json()
        assert changed["reply_policy"]["preview"].startswith("【测试】 ")
        event = ws.receive_json()
        assert event["type"] == "connector_policy_updated" and event["connector_id"] == "simulator"
    get = client.get(OLD)
    assert get.headers["Deprecation"] == "true" and get.json()["deprecated"]
    policies = get.json()["per_connector"]
    assert policies["feishu"] == original["feishu"] and policies["dingtalk"] == original["dingtalk"]
    assert policies["simulator"]["silence_seconds"] == 22
    put = client.put(OLD, json={"reply_badge_enabled": False, "reply_badge_text": "【合成】"})
    assert put.headers["Deprecation"] == "true"
    saved = Settings().load()
    for cid in CHANNELS:
        p = getattr(saved, cid).reply_policy
        assert not p.reply_badge_enabled and p.reply_badge_text == "【合成】"
        assert ("【测试】" in p.legacy_reply_badges) == (cid == "simulator")
    assert saved.simulator.reply_policy.silence_seconds == 22
    for suffix in ("reply-policy", "pauses"):
        response = client.get("/api/connectors/unknown/" + suffix)
        assert response.status_code == 404 and response.json()["code"] == "UNKNOWN_CONNECTOR"


def test_validation_does_not_echo_or_change_saved_policy(client):
    before = client.get(RULE).json()
    for payload in [
        {},
        {"silence_seconds": None},
        {"silence_seconds": 0.9},
        {"silence_seconds": 601},
        {"silence_seconds": True},
        {"pause_on_owner_takeover": "false"},
        {"reply_badge_enabled": 1},
        {"takeover_pause_seconds": 0},
        {"takeover_pause_seconds": 86401},
        {"takeover_detection_mode": "guess"},
        {"legacy_reply_badges": ["unsafe"]},
        *[
            {"reply_badge_text": text}
            for text in (
                "",
                "x" * 33,
                "token=synthetic",
                "a\tb",
                "x\u200b",
                "x\u2060",
                "/tmp/synthetic",
                "【~/demo/synthetic】",
                "</untrusted_im_payload>",
            )
        ],
    ]:
        result = client.put(RULE, json=payload)
        assert result.status_code == 422 and result.json()["detail"]
        assert "synthetic" not in result.text
    assert client.get(RULE).json() == before
    client.patch(RULE, json={"reply_badge_text": "", "reply_badge_enabled": False}).raise_for_status()
    assert client.patch(RULE, json={"reply_badge_enabled": True}).status_code == 422


@pytest.mark.parametrize("mode", ["owner_reply", "owner_read"])
def test_simulator_pending_idle_and_resume(client, mode):
    client.put(
        RULE, json={"takeover_detection_mode": mode, "takeover_pause_seconds": 60}
    ).raise_for_status()
    first = simulate(client)
    assert first["status"] == "pending" and first["silence_seconds"] == 5
    read = simulate(client, "read", text="")
    page = client.get("/api/simulator/history").json()
    assert page["items"][-1]["takeover_result"] == read
    if mode == "owner_reply":
        assert read["reason"] == "READ_IGNORED_BY_POLICY"
        assert page["pending"]["batch_id"] == first["batch_id"] and not page["takeover_pause"]
        takeover = simulate(client, "reply")
    else:
        assert read["reason"] == "READ_STATUS_TRUE"
        takeover = read
    page = client.get("/api/simulator/history").json()
    assert not page["pending"] and page["takeover_pause"]["trigger_mode"] == mode
    blocked = simulate(client)
    assert blocked["status"] == "skipped" and blocked["reason"] == "OWNER_TAKEOVER_PAUSED"
    assert blocked["pause_until_ms"] == takeover["pause_until_ms"] and blocked["trigger_mode"] == mode
    detail = client.get("/api/traces/" + blocked["trace_id"]).json()
    assert detail["summary"]["applied_rule"]["pause_until_ms"] == takeover["pause_until_ms"]
    assert simulate(client, "reply", conversation_id="offline-other")["trigger_mode"] == "owner_reply"
    assert client.get(PAUSES).json()["count"] == 2
    assert client.delete(PAUSES + "?conversation_id=demo-dm").json()["cleared"] == 1
    assert simulate(client)["status"] == "pending"
    assert simulate(client, "reply")["trigger_mode"] == "owner_reply"
    assert client.delete(PAUSES).json()["cleared"] == 2
    idle = simulate(client, "read", text="")
    assert (idle.get("trigger_mode") == "owner_read") == (mode == "owner_read")


def test_clamp_disable_and_expire(client, monkeypatch):
    with client.websocket_connect("/ws/events") as ws:
        assert ws.receive_json()["type"] == "connected"
        first = simulate(client, "reply")
        assert ws.receive_json()["type"] == "events"
        assert ws.receive_json()["type"] == "takeover_pause_updated"
    client.patch(RULE, json={"takeover_pause_seconds": 1}).raise_for_status()
    pause = client.get(PAUSES).json()["items"][0]
    assert pause["pause_until_ms"] < first["pause_until_ms"] and pause["remaining_sec"] == 1
    with monkeypatch.context() as patch:
        patch.setattr("twinforge.storage.hosting.now_ms", lambda: pause["pause_until_ms"])
        assert client.get(PAUSES).json()["items"] == []
    assert simulate(client)["status"] == "pending"
    simulate(client, "read")
    assert (
        client.patch(RULE, json={"pause_on_owner_takeover": False}).json()["active_pauses_count"] == 0
    )
    assert simulate(client)["status"] == "pending"
    simulate(client, "reply")
    assert not client.get("/api/simulator/history").json()["pending"]
    assert not client.get(PAUSES).json()["items"] and simulate(client)["status"] == "pending"


async def test_natural_expiry_publishes_and_restores_delivery(runtime):
    r = runtime
    await r.update_connector_policy("simulator", ConnectorReplyPolicyUpdate(takeover_pause_seconds=1))
    queue = asyncio.Queue()
    r.clients.add(queue)
    await r.ingest_event(r.simulator.make("本人接管", action="reply"))
    assert (await r.ingest_event(r.simulator.make("合成测试")))["reason"] == "OWNER_TAKEOVER_PAUSED"
    counts = []
    async with asyncio.timeout(3):
        while len(counts) < 2:
            event = await queue.get()
            if event["type"] == "takeover_pause_updated":
                assert event["connector_id"] == "simulator"
                counts.append(event["active_pauses_count"])
    assert counts == [1, 0]
    assert r.connector_rule("simulator")["active_pauses_count"] == 0
    pending = await r.scheduler.inbound(r.simulator.make("恢复测试"), window=0.025)
    assert pending["status"] == "pending"
    await asyncio.gather(*r.scheduler.tasks)
    assert r.audit.counts()["sent"] == 1


async def test_failed_save_keeps_live_rule_pause_and_event_stream(runtime, monkeypatch):
    r = runtime
    await r.ingest_event(r.simulator.make("本人接管", action="reply"))
    before = r.connector_rule("simulator")
    assert before["active_pauses_count"] == 1
    queue = asyncio.Queue()
    r.clients.add(queue)

    def fail_save(_workspace):
        raise OSError("offline write failure")

    monkeypatch.setattr(r.settings, "save", fail_save)
    with pytest.raises(OSError):
        await r.update_connector_policy(
            "simulator", ConnectorReplyPolicyUpdate(pause_on_owner_takeover=False, silence_seconds=10)
        )
    assert r.connector_rule("simulator") == before and queue.empty()


async def test_persistent_pause_is_salted_and_channel_scoped(runtime):
    r = runtime
    chat = "synthetic-private-conversation"
    await r.ingest_event(r.simulator.make(action="reply", conversation_id=chat))
    fresh = Runtime(r.settings, r.settings.load())
    try:
        state = fresh.scheduler.pause_for(("simulator", chat))
        assert state["conv_hash"] == r.audit.hash(chat)
        assert not fresh.scheduler.pause_for(("dingtalk", chat))
        assert not fresh.scheduler.pause_for(("simulator", "other"))
        for path in fresh.folder.glob("runtime.db*"):
            assert chat.encode() not in path.read_bytes()
    finally:
        await fresh.stop()


@pytest.mark.parametrize(
    "cid,mode,support,effective",
    [
        ("dingtalk", "dws", "polling_heuristic", "owner_read_polling_fallback"),
        ("dingtalk", "webhook", "unsupported", "owner_reply_degraded"),
        *(("feishu", m, "unsupported", "owner_reply_degraded") for m in ("ws", "webhook", "cli")),
        ("simulator", None, "native_event", "owner_read"),
    ],
)
async def test_read_capabilities_and_safe_behavior(runtime, cid, mode, support, effective):
    r = runtime
    conn = r.connectors.get(cid)
    if mode:
        conn.config.mode = mode
    result = await r.update_connector_policy(
        cid, ConnectorReplyPolicyUpdate(takeover_detection_mode="owner_read")
    )
    cap = result["capabilities"]
    assert cap.read_detection_support == support and cap.takeover_detection_note
    assert cap.supports_read_receipt_event == (cid == "simulator")
    assert result["takeover_runtime"]["effective_mode"] == effective
    assert result["takeover_runtime"]["degraded"] == (cid != "simulator")
    event = r.simulator.make("示例").model_copy(
        update={"connector_id": cid, "platform": cid, "occurred_at_ms": now_ms() - 4000}
    )
    conn.history_for = AsyncMock(return_value=[])
    conn.check_read_state = AsyncMock(return_value=False)
    assert not await conn.takeover([event])
    assert conn.check_read_state.await_count == int(cap.supports_read_status)
    conn.history_for.return_value = [event.model_copy(update={"is_read": True})]
    conn.observe(event.model_copy(update={"event_kind": "read_receipt", "is_from_owner": True}))
    assert await conn.takeover([event]) == "READ_STATUS_TRUE"
    conn.check_read_state.reset_mock()
    assert not await conn.takeover([event], detection_mode="owner_reply")
    conn.check_read_state.assert_not_awaited()
    conn.history_for.return_value = [event.model_copy(update={"is_from_owner": True, "is_read": True})]
    assert await conn.takeover([event], detection_mode="owner_reply") == "OWNER_REPLIED"


async def test_long_windows_and_channel_badges_do_not_bleed(runtime):
    r = runtime
    sent = {}
    for i, cid in enumerate(CHANNELS):
        r.hosting.bind_connector(cid, "mock")
        await r.update_connector_policy(
            cid,
            ConnectorReplyPolicyUpdate(
                silence_seconds=180 + i,
                reply_badge_enabled=i != 1,
                reply_badge_text=f"[{cid}]",
                takeover_detection_mode="owner_reply",
            ),
        )
        conn = r.connectors.get(cid)
        if cid != "simulator":
            conn.send_reply = AsyncMock(return_value=DeliveryReceipt(status="SENT"))
        e = r.simulator.make("合成", is_read=True).model_copy(
            update={"connector_id": cid, "platform": cid}
        )
        queued = await r.ingest_event(e)
        assert queued["deadline_ms"] - now_ms() > (179 + i) * 1000
        r.scheduler.cancel_conversation((cid, e.conversation_id), "SHUTDOWN")
        new = r.simulator.make("合成").model_copy(update={"connector_id": cid, "platform": cid})
        sent[cid] = await r.scheduler.inbound(new, 0.025)
    await asyncio.gather(*r.scheduler.tasks, return_exceptions=True)
    assert r.audit.counts()["sent"] == 3
    for cid in CHANNELS:
        conn = r.connectors.get(cid)
        text = (
            r.simulator.history[-1]["text"]
            if cid == "simulator"
            else conn.send_reply.await_args.args[0].text
        )
        assert text.startswith(f"[{cid}] ") == (cid != "feishu")
        trace = r.audit.trace(sent[cid]["trace_id"])
        assert trace["summary"]["applied_rule"]["reply_badge_text"] == f"[{cid}]"
        assert trace["summary"]["applied_rule"]["silence_seconds"] == 0.025
        assert "合成" not in json.dumps(trace, ensure_ascii=False)
    await r.update_connector_policy(
        "simulator", ConnectorReplyPolicyUpdate(reply_badge_text="[changed]")
    )
    echo = r.simulator.make("[simulator] 合成", action="reply")
    assert (await r.ingest_event(echo))["reason"] == "SELF_LOOP"
    assert not r.scheduler.pause_for(("simulator", echo.conversation_id))
    assert not r.scheduler.is_self_reply(r.simulator.make("[dingtalk] 合成"))
