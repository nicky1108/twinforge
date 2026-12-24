"""Synthetic read-only search results. No real CLI, account or network."""

import asyncio
import json
import subprocess
from unittest.mock import AsyncMock, Mock

import pytest
from twinforge.agents import AgentResponse
from twinforge.config import DingConfig, LiveKnowledgeSpace
from twinforge.connectors.dingtalk import DingTalkConnector
from twinforge.knowledge import KnowledgeSource
from twinforge.reply_plugins.material_forward.history_index import SentMaterialIndex
from twinforge.reply_plugins.policy import account_scope
from twinforge.storage import now_ms

REQUEST = "星河云仓的方案发我下"
DOC = {
    "name": "星河云仓科技实训营分享",
    "nodeId": "training",
    "docType": "pdf",
    "url": "dingtalk://example.invalid/private",
    "modifiedTime": None,
}
DRIVE = {"name": "星河云仓科技评分汇总", "nodeId": "scores", "type": "ALIDOC", "creatorId": "demo"}


def response(payload):
    return subprocess.CompletedProcess([], 0, stdout=json.dumps(payload).encode())


@pytest.fixture
def run_cli(monkeypatch):
    run = Mock()
    monkeypatch.setattr("twinforge.connectors.dingtalk.subprocess.run", run)
    return run


def test_metadata_only_and_read_only_commands(run_cli):
    conn = DingTalkConnector(config=DingConfig(cli_profile="sample"))
    run_cli.side_effect = [
        response({"ok": True, "data": {"documents": [DOC], "hasMore": True, "nextCursor": "next"}}),
        response({"ok": True, "outcome": "success", "data": {"files": [DRIVE], "count": 1}}),
    ]
    assert conn.search_material_metadata("星河云仓", limit=4) == [
        {"title": DOC["name"], "node_id": "training", "extension": "pdf", "source": "dws_doc"},
        {"title": DRIVE["name"], "node_id": "scores", "extension": "alidoc", "source": "dws_drive"},
    ]
    assert run_cli.call_count == 2
    for call, service in zip(run_cli.call_args_list, ("doc", "drive")):
        assert call.args[0] == [
            "dws",
            "--profile",
            "sample",
            service,
            "+search",
            "--query",
            "星河云仓",
            "--limit",
            "4",
            "-f",
            "json",
        ]
        assert call.kwargs["timeout"] <= 4 and call.kwargs["check"]


@pytest.mark.parametrize("payload", [[DOC], {"documents": [DOC]}, {"data": [DOC]}])
def test_search_envelopes_and_one_provider_timeout(run_cli, payload):
    run_cli.side_effect = [response(payload), subprocess.TimeoutExpired("dws", 3.5)]
    (item,) = DingTalkConnector().search_material_metadata("星河云仓")
    assert item["node_id"] == "training" and item["source"] == "dws_doc"
    assert "--profile" not in run_cli.call_args.args[0]


def test_invalid_rows_and_provider_failures(run_cli):
    conn = DingTalkConnector()
    run_cli.side_effect = [
        response({"ok": False, "documents": [DOC]}),
        response(
            {
                "files": [
                    None,
                    {},
                    {**DRIVE, "name": ""},
                    {**DRIVE, "nodeId": "../scores"},
                    {**DRIVE, "name": DOC["url"]},
                    {**DRIVE, "type": "FOLDER"},
                    {**DRIVE, "nodeId": None, "url": "https://alidocs.dingtalk.com/i/nodes/scores"},
                ]
            }
        ),
        subprocess.CompletedProcess([], 0, stdout=b"bad json"),
        subprocess.CalledProcessError(1, "dws"),
        FileNotFoundError(),
    ]
    assert conn.search_material_metadata("--help") == []
    assert not run_cli.called
    for _ in range(3):
        assert conn.search_material_metadata("星河云仓") == []


async def test_simulator_global_fuzzy_review_and_local_delivery(runtime, run_cli):
    r = runtime
    await r.update_reply_plugin("material_forward", {"enabled": True, "mode": "dry_run"})
    r.ws.dingtalk.cli_profile = "sample"
    ding = r.connectors.get("dingtalk")
    ding.send_reply = AsyncMock(side_effect=AssertionError)
    ding.send_action = AsyncMock(side_effect=AssertionError)
    run_cli.side_effect = [
        response({"data": {"documents": [DOC, {"name": "产品方案", "nodeId": "product"}]}}),
        response({"files": [DOC]}),
    ]
    r.router.generate = AsyncMock(return_value=AgentResponse(reply_text="示例草稿"))
    await r.scheduler.inbound(r.simulator.make(REQUEST), window=0.001)
    await asyncio.gather(*r.scheduler.tasks)
    (review,) = r.scheduler.plugins.list_reviews()
    assert review["title"] == DOC["name"] and review["source"] == "dws_doc"
    assert review["decision"] == "review" and 65 <= review["top_score"] < 85
    assert review["candidate_count"] == 2 and review["eligible_count"] == 1
    assert await r.scheduler.approve_plugin(review["id"]) == "SENT"
    assert r.simulator.history[-1]["text"].endswith("https://alidocs.dingtalk.com/i/nodes/training")
    assert run_cli.call_count == 2
    assert run_cli.call_args.args[0][1:3] == ["--profile", "sample"]
    ding.send_reply.assert_not_awaited()
    ding.send_action.assert_not_awaited()
    assert DOC["url"] not in repr(r.simulator.history)
    assert DOC["name"] not in repr(r.audit.actions.recent())
    assert not (r.folder / "sent_materials.db").exists()


async def test_global_hits_are_scored_only_for_authorized_core_matches(runtime):
    r = runtime
    await r.update_reply_plugin("material_forward", {"enabled": True, "mode": "live"})
    sim = r.simulator
    engine = r.scheduler.plugins
    hits = [
        {"source": "dws_doc", "title": "产品方案", "node_id": "other"},
        {"source": "dws_doc", "title": "星河云仓机密方案", "node_id": "restricted"},
        {"source": "dws_drive", "title": "星河云仓科技方案", "node_id": ""},
    ]
    sim.search_material_metadata = Mock(return_value=hits)
    turn = engine.prepare(sim, [sim.make(REQUEST)], "no-match")
    engine.plan(turn, "")
    assert turn.plan.audit.decision == "fallback"
    assert turn.plan.audit.top_score == turn.plan.audit.eligible_count == 0
    assert turn.plan.audit.filtered_count == 2
    hits.extend(
        [
            {"source": "dws_doc", "title": DOC["name"], "node_id": DOC["nodeId"]},
            {"source": "dws_drive", "title": DRIVE["name"], "node_id": DRIVE["nodeId"]},
        ]
    )
    turn = engine.prepare(sim, [sim.make(REQUEST)], "ambiguous")
    engine.plan(turn, "")
    assert turn.plan.audit.decision == "auto_send" and turn.plan.audit.reason == "CHOICE_OFFERED"
    assert f"1. 《{DOC['name']}》\n2. 《{DRIVE['name']}》" in turn.plan.text
    assert "机密" not in turn.plan.text and not turn.plan.resource
    assert turn.plan.audit.eligible_count == 2 and engine.valid(turn)
    sim.material_access = False
    assert not engine.valid(turn)


async def test_simulator_collects_local_live_history_global_and_demo(runtime, monkeypatch, tmp_path):
    r = runtime
    monkeypatch.setenv("DING_OWNER_ID", "demo-owner")
    r.ws.dingtalk.cli_profile = "sample"
    await r.update_reply_plugin("material_forward", {"enabled": True, "mode": "live"})
    folder = tmp_path / "documents"
    folder.mkdir()
    (folder / "产品演示稿.pdf").write_bytes(b"example")
    uid = r.knowledge.register(KnowledgeSource(path=str(folder), disclosure_scope="workspace_internal"))
    r.knowledge.sync(uid)
    r.ws.live_knowledge_spaces = [
        LiveKnowledgeSpace(
            id="s", name="Demo", workspace_url="space", disclosure_scope="workspace_internal"
        )
    ]
    live = {"title": "产品科技方案", "space_id": "s", "node_id": "demo-live"}
    r.live_kb.search = AsyncMock(return_value={"items": [live]})
    r.simulator.search_material_metadata = Mock(
        return_value=[{"title": "产品报告", "node_id": "other", "source": "dws_drive"}]
    )
    history = SentMaterialIndex(r.audit, account_scope(r.ws, r.audit))
    history.sync(
        [
            {
                "senderOpenDingTalkId": "demo-owner",
                "conversationId": "demo-dm",
                "messageId": "sample",
                "msgType": "file",
                "fileName": "产品文档.pdf",
                "sentAtMs": now_ms(),
            }
        ],
        owner_open_id="demo-owner",
        conversation_id="demo-dm",
        opt_in=True,
    )
    engine = r.scheduler.plugins
    turn = await engine.prepare_async(
        r.simulator,
        [r.simulator.make("产品方案发我")],
        "sample",
        knowledge=r.knowledge,
        live_kb=r.live_kb,
    )
    _, items = turn.evidence["material_forward"]
    assert [item.source for item in items[:5]] == ["local", "live", "history", "dws_drive", "simulator"]
    assert not items[0].target_id and items[2].target_id == "sample"
    r.live_kb.search.assert_awaited_once_with(
        "产品", zone="internal_dm", space_ids=["s"], read_body=False
    )
    assert str(folder) not in repr(items)
    engine.plan(turn, "")
    assert turn.plan.audit.reason == "CHOICE_OFFERED"


def test_preview_live_metadata_and_access_gate(client, run_cli):
    r = client.app.state.runtimes["default"]
    r.ws.live_knowledge_spaces = [
        LiveKnowledgeSpace(
            id="s", name="Demo", workspace_url="space", disclosure_scope="workspace_internal"
        )
    ]
    live = {"space_id": "s", "title": DOC["name"], "node_id": "training"}
    r.live_kb.search = AsyncMock(return_value={"items": [live]})
    run_cli.side_effect = FileNotFoundError

    def preview(**changes):
        resp = client.post("/api/reply-plugins/preview", json={"text": REQUEST, **changes})
        return resp.raise_for_status().json()["decisions"][0]

    assert preview(material_access=False)["decision"] == "fallback"
    assert preview(verified=False)["decision"] == "deny"
    assert preview(zone="external")["decision"] == "deny"
    assert preview(text="哈哈")["decision"] == "skip"
    assert preview(text="薪资报告发我")["decision"] == "deny"
    assert not run_cli.called
    r.live_kb.search.assert_not_awaited()
    decision = preview()
    assert decision["decision"] == "review" and decision["eligible_count"] == 1
    assert DOC["name"] not in str(decision) and not r.simulator.history
    assert "actions" not in vars(r.audit)
    r.live_kb.search.assert_awaited_once()
    run_cli.assert_called_once()
