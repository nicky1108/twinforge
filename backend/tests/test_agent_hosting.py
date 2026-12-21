"""End-to-end hosting tests. The autouse fixture isolates PATH and workspace state."""

import asyncio
import json
import os
import signal
import sqlite3
import sys
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from ma_openapi_stub import MAStub
from twinforge.agents import AgentRequest, CapabilityProbe, MAOpenAPIError
from twinforge.agents.ma_openapi import MA_ID
from twinforge.api import create_app
from twinforge.config import AgentLinkInput, AgentSettings, Routing, Settings
from twinforge.connectors.base import DeliveryReceipt
from twinforge.runtime import Runtime
from twinforge.storage import HostingError, HostingStore, TwinAgentAlreadyRunningError
from twinforge.storage.hosting import SCHEMA_V1

MA = "/api/agents/qwenwork-ma"
SIM = "/api/connectors/simulator/binding"
CLI = {"protocol": "cli", "cli_mode": "oneshot_exec"}
STREAM = {"protocol": "cli", "cli_mode": "stream_json_daemon", "max_turns": 2}
ACP = {"protocol": "acp"}
FAKE = r"""
import json,sys,os,time
args=sys.argv[1:]
def emit(data):
    print(json.dumps(data),flush=True)
def result(i,data):
    emit({"jsonrpc":"2.0","id":i,"result":data})
def pid():
    with open(__file__+".pid","w") as f:
        f.write(str(os.getpid()))
if "--version" in args:
    print("1.2.3")
elif "--help" in args:
    print("--stdio --sandbox" if "acp" in args else HELP)
elif "acp" in args or "--acp" in args:
    pid()
    for line in sys.stdin:
        msg=json.loads(line)
        method=msg["method"]
        i=msg.get("id")
        if method=="initialize":
            if MODE=="hang": time.sleep(60)
            if MODE=="bad":
                emit({"jsonrpc":"2.0","id":i,"error":{"message":"denied"}})
                continue
            result(i,{"protocolVersion":1,"agentInfo":{"name":"local"},"agentCapabilities":{}})
        elif method=="session/new":
            result(i,{"sessionId":"session"})
        elif method=="session/prompt":
            emit({"id":99,"method":"session/request_permission"})
            assert json.loads(sys.stdin.readline())["result"]["outcome"]["outcome"]=="cancelled"
            emit({"id":98,"method":"fs/write_text_file"})
            assert json.loads(sys.stdin.readline())["error"]["code"]==-32601
            for text in ['{"action":"reply",','"reply_text":"verified"}']:
                emit({"method":"session/update","params":{"update":{"sessionUpdate":"agent_message_chunk","content":{"text":text}}}})
            result(i,{"stopReason":"end_turn"})
elif MODE=="exit":
    sys.exit(1)
else:
    pid()
    if MODE=="slow": time.sleep(60)
    if "stream-json" in args:
        for line in sys.stdin:
            emit({"action":"reply","reply_text":str(os.getpid())})
    else:
        sys.stdin.read()
        emit({"action":"reply","reply_text":"single"})
"""


def install(path, name="agy", help_text="  acp\n--input-format stream-json", mode=""):
    binary = path / name
    binary.write_text(f"#!{sys.executable}\nHELP={help_text!r}\nMODE={mode!r}\n" + FAKE)
    binary.chmod(0o700)
    return str(binary)


def req(session="demo"):
    return AgentRequest(trace_id="test", workspace_id="default", user_payload="示例", session=session)


def gone(pid):
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


async def wait_until(check):
    async with asyncio.timeout(4):
        while not check():
            await asyncio.sleep(0.01)


async def settle(r):
    async with asyncio.timeout(5):
        await asyncio.gather(*r.scheduler.tasks, return_exceptions=True)


def item(client, aid=MA_ID):
    return next(x for x in client.get("/api/agents").json()["items"] if x["id"] == aid)


def error(response, code, status=409):
    assert response.status_code == status
    payload = response.json()
    assert payload["code"] == code and payload["message"] and payload["detail"]
    return payload


@pytest.fixture
def ma(monkeypatch):
    with MAStub() as server:
        monkeypatch.setenv("MA_TEST_TOKEN", server.token)
        yield server


async def start_ma(r, ma, **options):
    await r.hosting.link(MA_ID, AgentLinkInput(**(ma.link | options)))
    await r.hosting.start(MA_ID, switch=True)
    r.hosting.bind_connector("simulator", MA_ID, reassign=True)


async def test_catalog_and_acp_handshake(tmp_path):
    path = install(tmp_path)
    install(tmp_path, "codex", "exec --json")
    caps = await CapabilityProbe(tmp_path / "run").run()
    assert len(caps) == 10
    assert {k for k, v in caps.items() if v.available} == {"agy", "codex", "mock", MA_ID}
    assert sum(v.status == "uninstalled" for v in caps.values()) == 6
    assert caps[MA_ID].status == "detected" and not caps[MA_ID].linked
    assert caps["agy"].supported_protocols == ["acp", "cli"]
    assert caps["agy"].acp_command == [path, "acp", "--stdio", "--sandbox"]
    assert caps["agy"].acp_info["protocol_version"] == 1
    assert caps["agy"].recommended_protocol == "acp"
    assert caps["codex"].supported_cli_modes == ["oneshot_exec"]
    gone(int((tmp_path / "agy.pid").read_text()))


async def test_flag_acp_and_cli_modes(tmp_path):
    binary = install(tmp_path, "opencode", "--acp")
    install(tmp_path, help_text="--input-format stream-json")
    caps = await CapabilityProbe(tmp_path / "run").run()
    assert caps["opencode"].acp_command == [binary, "--acp"]
    assert caps["opencode"].recommended_protocol == "acp"
    assert caps["agy"].supported_cli_modes == ["stream_json_daemon", "oneshot_exec"]


async def test_hanging_probe_reaped(tmp_path):
    install(tmp_path, mode="hang")
    async with asyncio.timeout(10):
        caps = await CapabilityProbe(tmp_path / "run").run()
    assert caps["agy"].supported_protocols == ["cli"]
    assert "超时" in caps["agy"].acp_info["error"]
    gone(int((tmp_path / "agy.pid").read_text()))


def test_link_verify_and_restart(tmp_path):
    install(tmp_path)
    install(tmp_path, "codex", "exec --json")
    with TestClient(create_app()) as c:
        c.post("/api/agents/mock/stop")
        for aid, config in [("agy", ACP), ("codex", CLI), ("mock", {"protocol": "mock"})]:
            path = "/api/agents/" + aid
            assert c.post(path + "/verify", json=config).json()["ok"]
            assert c.post(path + "/link", json=config).json()["agent"]["status"] == "linked_stopped"
    with TestClient(create_app()) as c:
        assert c.get("/api/health").json()["active_agent"] is None
        for aid in ("agy", "mock", "codex"):
            assert item(c, aid)["status"] == "linked_stopped"
        assert item(c, "codex")["link_config"]["binary_path"] == str(tmp_path / "codex")


def test_handshake_failure_and_private_validation(client, tmp_path):
    binary = install(tmp_path, mode="bad")
    path = "/api/agents/agy/link"
    error(client.post(path, json=ACP | {"binary_path": binary}), "HANDSHAKE_FAILED", 400)
    assert not item(client, "agy")["linked"]
    for key, value in [
        ("command_args", "Bearer test-private-value"),
        ("command_args", "--token"),
        ("command_args", "--remote-control"),
        ("env_passthrough", "KEY=PRIVATE"),
    ]:
        res = client.post(path, json=CLI | {key: [value]})
        assert res.status_code == 422 and value not in res.text
    error(client.post(MA + "/link", json=CLI), "UNSUPPORTED_PROTOCOL", 400)
    error(client.post("/api/agents/unknown/start"), "UNKNOWN_AGENT", 404)
    error(client.get("/api/connectors/unknown/binding"), "UNKNOWN_CONNECTOR", 404)
    error(client.get("/api/health?workspace=missing"), "UNKNOWN_WORKSPACE", 404)


def test_edit_and_unlink_guard(client, tmp_path):
    install(tmp_path)
    path = "/api/agents/agy"
    assert client.post(path + "/link", json=CLI).status_code == 200
    assert client.post(path + "/start", json={"switch": True}).status_code == 200
    error(client.put(path + "/link", json=CLI), "AGENT_RUNNING_MUST_STOP")
    error(client.delete(path + "/link?force=true"), "AGENT_RUNNING_MUST_STOP")
    client.post(path + "/stop")
    assert client.put(path + "/link", json=ACP).json()["agent"]["link_config"]["protocol"] == "acp"
    client.post(path + "/connectors", json={"connector_id": "dingtalk"})
    error(client.delete(path + "/link"), "AGENT_HAS_BOUND_CONNECTORS")
    res = client.delete(path + "/link?force=true").json()
    assert res["unbound_connectors"] == ["dingtalk"] and res["status"] == "detected"


async def test_acp_permission_and_stop(runtime, tmp_path):
    install(tmp_path)
    host = runtime.hosting
    await host.link("agy", AgentLinkInput(**ACP))
    pid = (await host.start("agy", switch=True))["agent"]["runtime"]["pid"]
    assert (await host.generate("agy", req())).reply_text == "verified"
    assert (await host.start("agy"))["agent"]["runtime"]["pid"] == pid
    await host.stop("agy")
    gone(pid)


async def test_stream_rotation_and_watchdog(runtime, tmp_path):
    install(tmp_path, help_text="--input-format stream-json")
    host = runtime.hosting
    await host.link("agy", AgentLinkInput(**STREAM))
    pid = (await host.start("agy", switch=True))["agent"]["runtime"]["pid"]
    first, second, third = [int((await host.generate("agy", req())).reply_text) for _ in range(3)]
    assert pid == first == second and third != pid
    gone(pid)
    assert host.active_agent()["pid"] == third
    os.kill(third, signal.SIGKILL)
    await wait_until(lambda: host.item("agy")["status"] == "error")
    assert host.item("agy")["link_config"]["last_error"] and host.active_agent() is None
    gone(third)
    await host.start("mock")


async def test_oneshot_inflight_stop(runtime, tmp_path):
    install(tmp_path, "codex", "exec --json", "slow")
    host = runtime.hosting
    await host.link("codex", AgentLinkInput(**CLI))
    await host.start("codex", switch=True)
    assert host.active_agent()["pid"] is None and host.active_agent()["hosted_mode"] == "logical"
    task = asyncio.create_task(host.generate("codex", req()))
    path = tmp_path / "codex.pid"
    await wait_until(lambda: path.exists() and path.stat().st_size)
    await host.stop("codex")
    with pytest.raises(asyncio.CancelledError):
        await task
    gone(int(path.read_text()))


def test_conflict_switch_and_failure(client, tmp_path):
    install(tmp_path, help_text="--input-format stream-json", mode="exit")
    path = "/api/agents/agy"
    error(client.post(path + "/start", json={"switch": True}), "AGENT_NOT_LINKED")
    assert client.post("/api/agents/mock/start").json()["already_running"]
    client.post(path + "/link", json=STREAM)
    fail = error(client.post(path + "/start"), "TWIN_AGENT_ALREADY_RUNNING")
    assert fail["running_agent_id"] == "mock" and fail["requested_agent_id"] == "agy"
    fail = error(client.post(path + "/start", json={"switch": True}), "AGENT_START_FAILED", 502)
    assert fail["agent_status"] == "error" and fail["previous_agent_id"] == "mock"
    assert item(client, "mock")["status"] == "linked_stopped"
    assert client.get("/api/agents").json()["active_agent"] is None


async def test_concurrent_start_and_unique_index(runtime, tmp_path):
    install(tmp_path, "codex", "exec --json")
    host = runtime.hosting
    await host.link("codex", AgentLinkInput(**CLI))
    await host.stop("mock")
    results = await asyncio.gather(
        *(host.start(aid) for aid in ["mock", "codex"] * 5), return_exceptions=True
    )
    assert sum(isinstance(r, TwinAgentAlreadyRunningError) for r in results) == 5
    assert sum(isinstance(r, dict) and r["already_running"] for r in results) == 4
    with pytest.raises(sqlite3.IntegrityError), runtime.hosting_store.write() as db:
        db.execute("UPDATE agent_configs SET status='running' WHERE linked_at IS NOT NULL")
    assert len(runtime.hosting_store.rows("SELECT * FROM agent_configs WHERE status='running'")) == 1


def test_exclusive_binding_and_batch_rollback(client, tmp_path):
    for aid in ("agy", "codex"):
        install(tmp_path, aid, "exec")
        assert client.post(f"/api/agents/{aid}/link", json=CLI).status_code == 200
    client.delete(SIM)
    path = "/api/connectors/dingtalk/binding"
    a = "/api/agents/agy/connectors"
    b = "/api/agents/codex/connectors"
    result = client.post(a, json={"connector_ids": ["dingtalk", "feishu"]}).json()
    assert result["bound_connectors"] == ["dingtalk", "feishu"]
    assert not client.put(path, json={"agent_id": "agy"}).json()["changed"]
    error(client.delete(b + "/dingtalk"), "CONNECTOR_ALREADY_BOUND")
    batch = error(
        client.post(b, json={"connector_ids": ["simulator", "dingtalk", "feishu"]}),
        "CONNECTOR_ALREADY_BOUND",
    )
    assert len(batch["conflicts"]) == 2 and client.get(SIM).json()["agent_id"] is None
    assert (
        error(client.put(path, json={"agent_id": "codex"}), "CONNECTOR_ALREADY_BOUND")[
            "current_agent_id"
        ]
        == "agy"
    )
    changed = client.put(path, json={"agent_id": "codex", "reassign": True}).json()
    assert changed["previous_agent_id"] == "agy" and changed["binding"]["agent_id"] == "codex"
    assert [c["connector_id"] for c in client.get(a).json()["items"]] == ["feishu"]
    store = client.app.state.runtimes["default"].hosting_store
    with pytest.raises(sqlite3.IntegrityError), store.write() as db:
        db.execute("""INSERT INTO connector_agent_bindings(twin_id,agent_id,connector_id,bound_at_ms,updated_at_ms)
            VALUES ('default','agy','dingtalk',1,1)""")
    assert client.delete(b + "/dingtalk").status_code == 200
    assert client.get(path).json()["agent_id"] is None


def test_unbound_simulator_and_webhook(client, monkeypatch, tmp_path):
    r = client.app.state.runtimes["default"]
    client.delete(SIM)
    assert (
        client.post("/api/simulator/inbound", json={"text": "hello"}).json()["reason"]
        == "UNBOUND_CONNECTOR"
    )
    r.ws.feishu.enabled = True
    monkeypatch.setenv("FEISHU_VERIFICATION_TOKEN", "example")
    event = {
        "header": {"event_type": "im.message.receive_v1", "event_id": "id", "token": "example"},
        "event": {
            "sender": {"sender_id": {"open_id": "sender"}},
            "message": {
                "message_id": "id",
                "chat_id": "chat",
                "message_type": "text",
                "content": {"text": "hello"},
            },
        },
    }
    assert client.post("/api/webhooks/feishu", json=event).json() == {"code": 0}
    audit = client.get("/api/audit").json()
    assert len(audit["decisions"]) == 2
    assert all(
        d["stage"] == "route" and d["reason_code"] == "UNBOUND_CONNECTOR" for d in audit["decisions"]
    )
    install(tmp_path, "codex", "exec")
    client.post("/api/agents/codex/link", json=CLI)
    client.put(SIM, json={"agent_id": "codex"})
    result = client.post("/api/simulator/inbound", json={"text": "hi"}).json()
    assert result["status"] == "skipped" and result["code"] == "BOUND_AGENT_NOT_RUNNING"
    assert not r.scheduler.pending and not r.audit.counts()["sent"]


@pytest.mark.parametrize("reason", ["UNBOUND_CONNECTOR", "BOUND_AGENT_NOT_RUNNING"])
async def test_second_gate(runtime, reason):
    await runtime.scheduler.inbound(runtime.simulator.make(text="hello"), window=0.05)
    if reason == "UNBOUND_CONNECTOR":
        await runtime.hosting.update_bindings(["simulator"], remove=True)
    else:
        await runtime.hosting.stop("mock")
    await settle(runtime)
    last = runtime.audit.recent()["decisions"][0]
    assert last["reason_code"] == reason and last["stage"] == "route" and last["outcome"] == "SKIPPED"
    assert not runtime.audit.counts()["sent"]


async def test_legacy_workspace_bootstrap_and_reconcile():
    settings = Settings()
    ws = settings.load()
    ws.dingtalk.enabled = True
    ws.agents = Routing(primary="agy", profiles={"agy": AgentSettings(model="example", effort="high")})
    settings.save(ws)
    r = Runtime(settings, settings.load())
    await r.start()
    row = r.hosting_store.configs()["agy"]
    assert row["status"] == "linked_stopped" and row["cli_mode"] == "stream_json_daemon"
    assert row["reasoning_effort"] == "high" and row["model"] == "example"
    assert set(r.hosting_store.bindings()) == {"simulator", "dingtalk"}
    await r.stop()
    r.hosting_store.set_state("agy", "running", pid=12345, started_at_ms=1)
    await r.start()
    assert not r.hosting_store.running()
    assert r.hosting_store.configs()["agy"]["pid"] is None
    await r.stop()


def test_migrate_v1_and_reject_downgrade(tmp_path):
    with sqlite3.connect(tmp_path / "runtime.db") as db:
        db.executescript(SCHEMA_V1)
        db.execute("PRAGMA user_version=1")
        db.execute("""INSERT INTO agent_configs(agent_id,status,protocol,model,linked_at,updated_at_ms)
                    VALUES ('agy','linked_stopped','acp','custom',1,1)""")
        db.execute("""INSERT INTO connector_agent_bindings(agent_id,connector_id,bound_at_ms,updated_at_ms)
                    VALUES ('agy','dingtalk',1,1)""")
    db.close()
    store = HostingStore(tmp_path, "default")
    assert store.configs()["agy"]["model"] == "custom"
    assert store.bindings()["dingtalk"]["agent_id"] == "agy"
    assert store.path.stat().st_mode & 0o777 == 0o600
    with store.write() as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 2
        assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        db.execute("PRAGMA user_version=3")
    with pytest.raises(RuntimeError):
        HostingStore(tmp_path, "default")


def test_ma_passive_discovery(client, monkeypatch):
    monkeypatch.delenv("MA_WORKSPACE_TOKEN", raising=False)

    def offline(*args, **kwargs):
        pytest.fail("Passive discovery made an HTTP request")

    monkeypatch.setattr("httpx.AsyncClient.request", offline)
    for result in (client.get("/api/agents"), client.post("/api/agents/probe")):
        agent = next(x for x in result.json()["items"] if x["id"] == MA_ID)
        assert agent["status"] == "detected" and not agent["linked"]
        assert not agent["token_configured"] and agent["display_name"] == "千问办公 MA"
        assert agent["supported_protocols"] == ["ma_openapi"] and agent["path"] is None


def test_ma_verify_and_persist(ma, caplog):
    with TestClient(create_app()) as c:
        listing = c.post(MA + "/verify", json=ma.link | {"remote_agent_id": None}).json()
        assert listing["handshake"]["available_agents"][0]["id"] == ma.agent
        assert not item(c)["linked"]
        result = c.post(MA + "/link", json=ma.link | {"base_url": ma.base_url + "/"})
        assert result.json()["agent"]["status"] == "linked_stopped"
        assert [call["path"] for call in ma.calls[-3:]] == ["/access", "/agents", f"/agents/{ma.agent}"]
        assert all(call["method"] == "GET" for call in ma.calls)
        assert ma.token not in result.text
        ma.detail = 403
        response = c.put(MA + "/link", json=ma.link)
        error(response, "HANDSHAKE_FAILED", 400)
        assert ma.token not in response.text
        for bad in (
            {"token_env_var": "Bearer " + ma.token},
            {"token_env_var": ma.token},
            {"token": ma.token},
            {"base_url": ma.base_url + "?token=" + ma.token},
            {"base_url": "http://example.org"},
            {"base_url": "https://user:pass@example.org"},
            {"base_url": ma.base_url + "/v1/managed-agent"},
            {"remote_agent_id": "invalid"},
            {"workspace_id": "default"},
            {"remote_agent_id": None},
        ):
            res = c.post(MA + "/link", json=ma.link | bad)
            assert res.status_code == 422 and ma.token not in res.text
    with TestClient(create_app()) as c:
        agent = item(c)
        assert agent["linked"] and agent["token_configured"]
        assert all(agent["link_config"][k] == v for k, v in ma.link.items())
        assert ma.token not in json.dumps(agent) and ma.token not in caplog.text
        folder = c.app.state.runtimes["default"].folder
        assert not any(ma.token.encode() in p.read_bytes() for p in folder.glob("runtime.db*"))


@pytest.mark.parametrize(
    "case", ["missing", "denied", "401", "403", "404", "archived", "timeout", "access401", "access503"]
)
def test_ma_failed_link_stays_detected(client, ma, case, monkeypatch):
    if case == "missing":
        monkeypatch.delenv("MA_TEST_TOKEN")
    elif case == "denied":
        ma.allowed = False
    elif case == "archived":
        ma.archived = True
    elif case == "timeout":
        ma.link["timeout_sec"] = 0.05
        ma.delay = 0.2
    elif case.startswith("access"):
        ma.access = int(case[6:])
    else:
        ma.detail = int(case)
    fail = error(client.post(MA + "/link", json=ma.link), "HANDSHAKE_FAILED", 400)
    assert ma.token not in json.dumps(fail)
    assert fail["token_configured"] == (case != "missing")
    assert not item(client)["linked"] and item(client)["status"] == "detected"
    if case == "missing":
        assert not ma.calls


@pytest.mark.parametrize("status", [403, 404])
def test_ma_workspace_token_and_switch_isolation(client, ma, status):
    ma.access = status
    assert not client.post(MA + "/link", json=ma.link).json()["handshake"]["handshake"][
        "access_checked"
    ]
    assert (
        client.post(
            "/api/workspaces", json={"workspace_id": "other", "display_name": "other"}
        ).status_code
        == 201
    )
    error(client.post(MA + "/start"), "TWIN_AGENT_ALREADY_RUNNING")
    assert client.post(MA + "/start", json={"switch": True}).json()["switched_from"] == "mock"
    summary = client.get("/api/health").json()["active_agent"]
    assert summary["id"] == MA_ID and summary["pid"] is None and summary["hosted_mode"] == "logical"
    assert client.get("/api/health?workspace=other").json()["active_agent"]["id"] == "mock"
    assert client.post("/api/agents/mock/start", json={"switch": True}).json()["switched_from"] == MA_ID
    assert item(client)["status"] == "linked_stopped"


@pytest.mark.parametrize("sse", [False, True])
async def test_ma_sessions_and_cursors(runtime, ma, sse, monkeypatch):
    monkeypatch.setenv("TWINFORGE_MA_SSE", str(int(sse)))
    await start_ma(runtime, ma, max_turns=2)
    ma.mode = "starting"
    ma.conflict = "IDEMPOTENCY_IN_PROGRESS"
    first = await runtime.hosting.generate(MA_ID, req())
    assert first.reply_text == "第1轮"
    create, retry = ma.matching("/sessions")
    assert create == retry and UUID(create["key"])
    assert set(create["body"]) == {"workspace_id", "agent_id", "initial_prompt", "locale", "timezone"}
    assert "untrusted_im_payload" in create["body"]["initial_prompt"]["text"]
    ma.mode = "reply"
    before = len(ma.calls)
    assert (await runtime.hosting.generate(MA_ID, req())).reply_text == "第2轮"
    assert len(ma.sessions) == 1 and len(ma.matching("/prompt")) == 1
    events = next(c for c in ma.calls[before:] if "/events" in c["path"])
    assert events["params"]["cursor"] == "2"
    assert bool(ma.matching("/events/stream")) == sse
    assert (await runtime.hosting.generate(MA_ID, req())).reply_text == "第1轮"
    assert len(ma.sessions) == 2 and not ma.matching("/cancel")


@pytest.mark.parametrize(
    "mode,reason", [("action", "MA_ACTION_REQUIRED"), ("blocked", "MA_CONTENT_BLOCKED")]
)
async def test_ma_no_send_and_notify(runtime, ma, mode, reason, monkeypatch):
    monkeypatch.setenv("TWINFORGE_MA_SSE", "1")
    ma.mode = mode
    await start_ma(runtime, ma)
    queue = asyncio.Queue()
    runtime.clients.add(queue)
    event = runtime.simulator.make(text="hello")
    await runtime.scheduler.inbound(event, window=0.01)
    await settle(runtime)
    audit = runtime.audit.recent()
    last = audit["decisions"][0]
    assert (last["stage"], last["outcome"], last["reason_code"]) == ("generate", "SKIPPED", reason)
    assert not audit["outbound"] and len(ma.matching("/cancel")) == 1
    if mode == "action":
        assert ma.matching("/question-response")[0]["body"] == {
            "tool_call_id": "confirm",
            "outcome": "cancelled",
        }
        notification = next(
            e
            for e in [queue.get_nowait() for _ in range(queue.qsize())]
            if e["type"] == "agent_action_required"
        )
        assert notification["trace_id"] == event.trace_id
        saved = runtime.hosting.item(MA_ID)["ma_info"]["last_action_required"]
        assert saved["summary"] == notification["summary"] and "已脱敏" in saved["summary"]
        assert ma.token not in str(saved) + str(notification) + str(audit)


@pytest.mark.parametrize("operation", ["stop", "switch", "takeover", "timeout"])
async def test_ma_inflight_cancel(runtime, ma, operation):
    ma.mode = "slow"
    ma.noop = operation == "switch"
    await start_ma(runtime, ma, timeout_sec=0.4 if operation == "timeout" else 5)
    await runtime.scheduler.inbound(runtime.simulator.make(text="hi"), window=0.01)
    await wait_until(ma.received.is_set)
    if operation == "takeover":
        await runtime.scheduler.inbound(runtime.simulator.make(action="read"))
    elif operation == "stop":
        await runtime.hosting.stop(MA_ID)
    elif operation == "switch":
        await runtime.hosting.start("mock", switch=True)
    await settle(runtime)
    assert len(ma.matching("/cancel")) == 1
    assert ma.matching("/cancel")[0]["body"] == {"turn_id": next(iter(ma.sessions.values()))["turn_id"]}
    assert not runtime.audit.counts()["sent"]


def test_ma_start_missing_and_stale_recovery(client, ma, monkeypatch):
    client.post(MA + "/link", json=ma.link)
    monkeypatch.delenv("MA_TEST_TOKEN")
    error(client.post(MA + "/start", json={"switch": True}), "AGENT_START_FAILED", 502)
    assert item(client)["status"] == "error" and not item(client)["token_configured"]
    store = client.app.state.runtimes["default"].hosting_store
    store.set_state(MA_ID, "running", started_at_ms=1)
    with TestClient(create_app()) as other:
        assert item(other)["status"] == "linked_stopped"
        assert not other.get("/api/agents").json()["active_agent"]


async def test_ma_unknown_outcome_never_resubmits(runtime, ma):
    await start_ma(runtime, ma)
    ma.conflict = "IDEMPOTENCY_OUTCOME_UNKNOWN"
    with pytest.raises(MAOpenAPIError):
        await runtime.hosting.generate(MA_ID, req())
    assert len(ma.matching("/sessions")) == 1 and not ma.sessions


@pytest.mark.parametrize("aid", ["mock", MA_ID])
async def test_two_channel_delivery_and_unlink(runtime, ma, aid):
    r = runtime
    host = r.hosting
    conn = r.connectors.get("dingtalk")
    conn.takeover = AsyncMock(return_value=None)
    conn.send_reply = AsyncMock(return_value=DeliveryReceipt(status="SENT"))
    ids = ["simulator", "dingtalk"]
    if aid == MA_ID:
        with pytest.raises(HostingError, match="链接"):
            await host.update_bindings(ids, aid, reassign=True)
        await host.link(aid, AgentLinkInput(**ma.link))
        await host.update_bindings(ids, aid, reassign=True)
        assert (await r.scheduler.inbound(r.simulator.make(text="test")))[
            "reason"
        ] == "BOUND_AGENT_NOT_RUNNING"
        await host.start(aid, switch=True)
    else:
        await host.update_bindings(ids, aid)
    for cid in ids:
        event = r.simulator.make(text="test").model_copy(update={"platform": cid, "connector_id": cid})
        assert (await r.scheduler.inbound(event, window=0.01))["status"] == "pending"
    await settle(r)
    assert r.audit.counts()["sent"] == 2
    assert all(o["agent_profile"] == aid for o in r.audit.recent()["outbound"])
    conn.send_reply.assert_awaited_once()
    await host.stop(aid)
    with pytest.raises(HostingError) as exc:
        await host.unlink(aid)
    assert exc.value.code == "AGENT_HAS_BOUND_CONNECTORS"
    assert (await host.unlink(aid, force=True))["status"] == "detected"
    assert not r.hosting_store.bindings()


@pytest.mark.parametrize("reuse", [False, True])
async def test_stop_while_awaiting_accepted_post(runtime, ma, reuse):
    await start_ma(runtime, ma)
    if reuse:
        await runtime.hosting.generate(MA_ID, req())
    ma.submit_delay = 0.2
    task = asyncio.create_task(runtime.hosting.generate(MA_ID, req()))
    await wait_until(
        lambda: ma.sessions and next(iter(ma.sessions.values()))["n"] == (2 if reuse else 1)
    )
    await runtime.hosting.stop(MA_ID)
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(ma.matching("/cancel")) == 1
    assert ma.matching("/cancel")[0]["body"]["turn_id"] == next(iter(ma.sessions.values()))["turn_id"]


async def test_ma_remote_termination_before_reuse(runtime, ma):
    await start_ma(runtime, ma)
    await runtime.hosting.generate(MA_ID, req())
    next(iter(ma.sessions.values()))["terminated"] = True
    assert (await runtime.hosting.generate(MA_ID, req())).reply_text == "第1轮"
    assert len(ma.sessions) == 2 and not ma.matching("/prompt")


@pytest.mark.parametrize("case", ["failed", "echo", "terminated", "revoked", "archived"])
async def test_ma_rejects_unsafe_or_failed_turn(runtime, ma, case):
    await start_ma(runtime, ma)
    if case == "failed":
        ma.turn_status = "failed"
    elif case == "revoked":
        ma.token = "replaced"
    elif case == "archived":
        ma.conflict = "AGENT_ARCHIVED"
    else:
        ma.mode = case
    await runtime.scheduler.inbound(runtime.simulator.make(text="hi"), window=0.01)
    await settle(runtime)
    last = runtime.audit.recent()["decisions"][0]
    assert last["reason_code"] == "AGENT_FAILED" and not runtime.audit.recent()["outbound"]
    message = runtime.hosting.item(MA_ID)["link_config"]["last_error"]
    assert message and ma.token not in message
    if case == "archived":
        assert "归档" in message


async def test_cli_takeover_rotates_without_false_crash(tmp_path, runtime):
    install(tmp_path, help_text="--input-format stream-json", mode="slow")
    host = runtime.hosting
    await host.link("agy", AgentLinkInput(**STREAM))
    await host.start("agy", switch=True)
    pid = host.active_agent()["pid"]
    task = asyncio.create_task(host.generate("agy", req()))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    gone(pid)
    current = host.active_agent()
    assert current["id"] == "agy" and current["pid"] != pid
    await host.stop("agy")
    gone(current["pid"])


def test_probe_before_first_start(tmp_path):
    settings = Settings()
    folder = settings.directory("default")
    store = HostingStore(folder, "default")
    asyncio.run(CapabilityProbe(folder / "runtime", store).run())
    with TestClient(create_app()) as client:
        assert client.get(SIM).json()["routable"]
        assert item(client, "mock")["status"] == "running"


def test_ma_state_binding_websocket(client, ma):
    with client.websocket_connect("/ws/events") as ws:
        assert ws.receive_json()["type"] == "connected"
        assert client.post(MA + "/link", json=ma.link).status_code == 200
        assert ws.receive_json()["status"] == "linked_stopped"
        assert client.post(MA + "/start", json={"switch": True}).status_code == 200
        assert ws.receive_json()["agent_id"] == "mock"
        started = ws.receive_json()
        assert (
            started["type"] == "agent_state"
            and started["protocol"] == "ma_openapi"
            and started["pid"] is None
        )
        client.put(SIM, json={"agent_id": MA_ID, "reassign": True})
        changed = ws.receive_json()
        assert changed["type"] == "connector_binding" and changed["previous_agent_id"] == "mock"
        assert changed["agent_id"] == MA_ID and changed["twin_id"] == "default"


async def test_ma_pending_question_blocks_followup(runtime, ma):
    await start_ma(runtime, ma)
    await runtime.hosting.generate(MA_ID, req())
    ma.mode = "action"
    result = await runtime.hosting.generate(MA_ID, req())
    assert not ma.matching("/prompt")
    assert result.action == "escalate_to_owner" and result.reason_code == "MA_ACTION_REQUIRED"
    assert [c["path"].split("/")[-1] for c in ma.calls[-2:]] == ["question-response", "cancel"]
