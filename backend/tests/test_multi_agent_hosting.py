"""v1.8 lifecycle isolation, durable bindings and strict dispatch."""

import asyncio
import json
import sqlite3
from unittest.mock import AsyncMock

import pytest
from test_agent_hosting import ACP, CLI, install, req, settle, wait_until
from test_codex_app_server import stub
from twinforge.config import AgentLinkInput, ConnectorReplyPolicyUpdate, EnterpriseContextConfig
from twinforge.connectors.base import DeliveryReceipt
from twinforge.storage import HostingStore
from twinforge.storage.hosting import MIGRATIONS

APP = {
    "protocol": "app_server",
    "reasoning_effort": "xhigh",
    "reply_model": "demo",
    "graph_model": "graph",
}


def test_upgrade_v4_reconcile_and_unique_binding(tmp_path):
    with sqlite3.connect(tmp_path / "runtime.db") as db:
        for v in range(1, 5):
            MIGRATIONS[v](db)
        db.execute("PRAGMA user_version=4")
        for aid, protocol in (("mock", "mock"), ("agy", "acp")):
            db.execute(
                """INSERT INTO agent_configs(agent_id,status,protocol,linked_at,updated_at_ms)
                         VALUES (?, 'linked_stopped', ?, 1, 1)""",
                (aid, protocol),
            )
        db.execute("""INSERT INTO connector_agent_bindings(agent_id,connector_id,bound_at_ms,updated_at_ms)
                      VALUES ('agy','feishu',1,1)""")
        db.execute("UPDATE agent_configs SET status='running' WHERE agent_id='agy'")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE agent_configs SET status='running' WHERE agent_id='mock'")
    db.close()
    store = HostingStore(tmp_path, "default")
    assert store.rows("PRAGMA user_version") == [{"user_version": 5}]
    assert not store.rows("PRAGMA foreign_key_check")
    assert store.bindings()["feishu"]["agent_id"] == "agy"
    store.set_state("mock", "running", started_at_ms=10)
    assert [row["agent_id"] for row in store.running_agents()] == ["agy", "mock"]
    with pytest.raises(sqlite3.IntegrityError), store.write() as db:
        db.execute("""INSERT INTO connector_agent_bindings(agent_id,connector_id,bound_at_ms,updated_at_ms)
                      VALUES ('mock','feishu',2,2)""")
    assert store.reconcile_on_startup() and not store.running_agents()
    assert store.configs()["agy"]["last_error"] and not store.configs()["mock"]["last_error"]
    assert not store.reconcile_on_startup()


async def test_concurrent_transports_route_audit_and_crash(runtime, tmp_path):
    r = runtime
    host = r.hosting
    install(tmp_path)
    stub(tmp_path / "codex")
    await asyncio.gather(
        host.link("agy", AgentLinkInput(**ACP)), host.link("codex", AgentLinkInput(**APP))
    )
    await asyncio.gather(host.start("agy"), host.start("codex"))
    assert r.health()["running_count"] == r.agents()["running_count"] == 3
    ec = r.enterprise_context_status()
    assert ec["running_agents_count"] == 3 and ec["ec_supported_by_active_agent"]
    assert set(ec["running_agent_ids"]) == {"mock", "agy", "codex"}
    assert host.role_agent("graph") == "codex"
    assert (await r.recall_knowledge("合成", agent_id="agy"))["agent_id"] == "agy"
    assert (await r.curate_graph("合成"))["agent_id"] == "codex"
    assert (await r.recall_knowledge("合成", agent_id="mock"))["agent_id"] == "mock"
    targets = {"simulator": "codex", "dingtalk": "agy"}
    channel = r.connectors.get("dingtalk")
    channel.send_reply = AsyncMock(return_value=DeliveryReceipt(status="SENT"))
    traces = {}
    queue = asyncio.Queue()
    r.clients.add(queue)
    for cid, aid in targets.items():
        await host.update_bindings([cid], aid, reassign=True)
        await r.update_connector_policy(cid, ConnectorReplyPolicyUpdate(reply_badge_text=f"[{cid}]"))
        e = r.simulator.make("合成输入").model_copy(update={"connector_id": cid, "platform": cid})
        traces[cid] = e.trace_id
        assert (await r.scheduler.inbound(e, 0.02))["agent_id"] == aid
    await settle(r)
    assert r.audit.counts()["sent"] == 2
    assert channel.send_reply.await_args.args[0].text.startswith("[dingtalk] ")
    message = r.simulator.history[-1]
    assert message["agent_id"] == "codex" and message["model_used"] == "demo"
    assert message["agent_name"] == "Codex" and message["reply_badge_enabled"]
    while not queue.empty():
        event = queue.get_nowait()
        if event["type"] in ("events", "decisions", "outbound"):
            assert targets[event["connector_id"]] == event["agent_id"]
    for cid, aid in targets.items():
        trace = r.audit.trace(traces[cid])
        (delivery,) = trace["outbound"]
        assert delivery["connector_id"] == cid and delivery["agent_id"] == aid
        summary = trace["summary"]
        rule = summary["applied_rule"]
        assert rule == json.loads(delivery["rule_meta_json"])
        assert rule["reply_badge_text"] == f"[{cid}]" and rule["bound_agent_id"] == aid
        assert summary["agent_id"] == aid and summary["model_used"] == delivery["model_used"]
        assert "合成输入" not in json.dumps(trace, ensure_ascii=False)
    summaries = {a["id"]: a for a in host.running_agents()}
    assert all(a["uptime_sec"] >= 0 for a in summaries.values())
    assert summaries["agy"]["pid"] and summaries["codex"]["pid"] is None
    assert set(summaries["mock"]["last_models_used"]) == {"recall"}
    assert set(summaries["agy"]["last_models_used"]) == {"recall", "reply"}
    assert set(summaries["codex"]["last_models_used"]) == {"graph", "reply"}
    host._handles["agy"].transport.worker.kill()
    await wait_until(lambda: host.item("agy")["status"] == "error")
    assert host.is_running("mock") and host.is_running("codex")
    result = await host.stop("codex")
    assert [a["id"] for a in result["running_agents"]] == ["mock"]
    assert (await host.generate("mock", req())).action == "reply"


async def test_parallel_start_does_not_block_stop_or_binding(runtime, tmp_path, monkeypatch):
    install(tmp_path)
    host = runtime.hosting
    await host.link("agy", AgentLinkInput(**ACP))
    entered, unblock = asyncio.Event(), asyncio.Event()
    launch = host._launch

    async def delay(*args, **kwargs):
        entered.set()
        await unblock.wait()
        return await launch(*args, **kwargs)

    monkeypatch.setattr(host, "_launch", delay)
    task = asyncio.create_task(host.start("agy"))
    try:
        async with asyncio.timeout(2):
            await entered.wait()
            await host.update_bindings(["simulator"], "agy", reassign=True)
            await host.stop("mock")
            assert host.resolve_route("simulator")["route_block_reason"] == "BOUND_AGENT_NOT_RUNNING"
    finally:
        unblock.set()
        await task
    assert host.resolve_route("simulator")["routable"]


async def test_no_unbound_or_stopped_fallback(runtime, tmp_path):
    r = runtime
    install(tmp_path)
    host = r.hosting
    await host.link("agy", AgentLinkInput(**ACP))
    await host.update_bindings(["simulator"], remove=True)
    with pytest.raises(RuntimeError, match="缺少绑定"):
        await r.router.generate(req())
    for agent, reason in [(None, "UNBOUND_CONNECTOR"), ("agy", "BOUND_AGENT_NOT_RUNNING")]:
        if agent:
            await host.update_bindings(["simulator"], agent)
        result = await r.ingest_event(r.simulator.make("合成"))
        assert result["reason"] == reason and result["status"] == "skipped"
        meta = r.audit.trace(result["trace_id"])["summary"]["applied_rule"]
        assert meta["running_agent_ids"] == ["mock"]
        assert meta["bound_agent_id"] == agent and meta["connector_id"] == "simulator"
    assert not host._handles["mock"].transport.invocations
    assert not r.audit.counts()["outbound"]


async def test_reassignment_during_generation_drops_stale_reply(runtime, tmp_path):
    r = runtime
    install(tmp_path)
    host = r.hosting
    await host.link("agy", AgentLinkInput(**ACP))
    await host.start("agy")
    generate = r.router.generate

    async def change(request):
        response = await generate(request)
        await host.update_bindings(["simulator"], "agy", reassign=True)
        return response

    r.router.generate = change
    await r.scheduler.inbound(r.simulator.make("合成"), 0.01)
    await settle(r)
    decision = r.audit.recent()["decisions"][0]
    assert decision["reason_code"] == "ROUTE_CHANGED"
    meta = json.loads(decision["meta_json"])
    assert meta["agent_id"] == "mock" and meta["bound_agent_id"] == "agy"
    assert not r.audit.counts()["outbound"]


async def test_ec_sync_failure_keeps_other_agents(runtime, tmp_path):
    host = runtime.hosting
    for aid in ("agy", "codex"):
        install(tmp_path, aid, help_text="exec --json")
        await host.link(aid, AgentLinkInput(**CLI))
        await host.start(aid)
    host._handles["agy"].transport.sync_mcp_policy = AsyncMock(side_effect=RuntimeError)
    synced = host._handles["codex"].transport.sync_mcp_policy = AsyncMock()
    await host.set_enterprise_context(EnterpriseContextConfig(), force_refresh=True)
    synced.assert_awaited_once()
    assert host.item("agy")["status"] == "error" and host.is_running("codex")
    result = await host.start("mock", switch=True)
    assert result["already_running"] and result["stopped_agents"] == ["codex"]
    assert len(result["running_agents"]) == 1


def test_non_im_explicit_agent_and_switch(client, tmp_path):
    install(tmp_path)
    path = "/api/agents/agy"
    client.post(path + "/link", json=ACP).raise_for_status()
    client.post(path + "/start").raise_for_status()
    assert client.get("/api/health").json()["running_count"] == 2
    for url, body in [
        ("/api/graph/curate", {"source_text": "示例"}),
        ("/api/knowledge/recall", {"query": "示例"}),
    ]:
        assert client.post(url, json={**body, "agent_id": "agy"}).json()["agent_id"] == "agy"
        assert client.post(url, json={**body, "agent_id": "codex"}).json()["code"] == "NO_RUNNING_AGENT"
    client.put(
        "/api/graph/config", json={"vault_path": str(tmp_path / "vault"), "create_if_missing": True}
    ).raise_for_status()
    result = client.post("/api/graph/curate/auto", json={"agent_id": "agy"}).raise_for_status().json()
    assert result["curation"]["agent_id"] == "agy" and result["curation"]["status"] == "completed"
    result = client.post(path + "/start", json={"switch": True}).json()
    assert result["stopped_agents"] == ["mock"] and result["already_running"]
    assert client.get("/api/agents").json()["active_agent"]["id"] == "agy"
