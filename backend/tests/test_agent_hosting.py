"""End-to-end hosting tests. The autouse fixture isolates PATH and workspace state."""

import asyncio
import json
import os
import signal
import sqlite3
import sys
from unittest.mock import AsyncMock
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient
from ma_openapi_stub import MAStub
from twinforge.agents import AgentRequest, CapabilityProbe, MAOpenAPIError
from twinforge.agents.ma_openapi import MA_ID
from twinforge.agents.models import _discovery_timeout, discover_models
from twinforge.agents.probe import environment, inspect_command
from twinforge.api import create_app
from twinforge.config import AgentLinkInput, AgentSettings, Routing, Settings
from twinforge.connectors.base import DeliveryReceipt
from twinforge.runtime import Runtime
from twinforge.storage import HostingError, HostingStore
from twinforge.storage.hosting import SCHEMA_V1, SCHEMA_V2, _migrate_v3

MA = "/api/agents/qwenwork-ma"
SIM = "/api/connectors/simulator/binding"
CLI = {"protocol": "cli", "cli_mode": "oneshot_exec"}
STREAM = {"protocol": "cli", "cli_mode": "stream_json_daemon", "max_turns": 2}
ACP = {"protocol": "acp"}
FAKE = r"""
import json,sys,os,time
args=sys.argv[1:]
scenario = {}
if os.path.isfile(__file__+".json"):
    with open(__file__+".json") as f:
        scenario = json.load(f)
def log(**fields):
    if scenario:
        with open(__file__+".calls","a") as f:
            print(json.dumps(dict(fields,pid=os.getpid())),file=f)
def emit(data):
    print(json.dumps(data),flush=True)
def result(i,data):
    emit({"jsonrpc":"2.0","id":i,"result":data})
def pid():
    with open(__file__+".pid","w") as f:
        f.write(str(os.getpid()))
def check_profile():
    for name, value in scenario.get("profile", {}).items():
        assert os.environ.get(name) == value, name
    if "cwd" in scenario:
        assert os.getcwd() == scenario["cwd"]
if "--version" in args:
    print("1.2.3")
elif "--help" in args:
    print("--stdio --sandbox" if "acp" in args else HELP)
elif args in (["models"],["--list-models"]):
    log(query=args)
    check_profile()
    time.sleep(scenario.get("cli_delay", 0))
    if scenario.get("check_proxy"):
        assert os.environ["HTTPS_PROXY"] == "http://127.0.0.1:3141"
        assert os.environ["http_proxy"] == "http://127.0.0.1:3142"
    print(scenario.get("output","unknown command"))
    print(scenario.get("stderr",""),file=sys.stderr)
    sys.exit(scenario.get("exit",0))
elif "acp" in args or "--acp" in args:
    pid()
    for line in sys.stdin:
        msg=json.loads(line)
        method=msg["method"]
        log(method=method,params=msg.get("params"))
        i=msg.get("id")
        if method=="initialize":
            if MODE=="hang": time.sleep(60)
            if MODE=="bad":
                emit({"jsonrpc":"2.0","id":i,"error":{"message":"denied"}})
                continue
            result(i,{"protocolVersion":1,"agentInfo":{"name":"local"},"agentCapabilities":{},
                      **scenario.get("initialize",{})})
        elif method=="session/new":
            check_profile()
            time.sleep(scenario.get("acp_delay", 0))
            if error := scenario.pop("acp_error", None):
                emit({"jsonrpc":"2.0","id":i,"error":{"code":-32000,"message":error,
                                                     "data":scenario.get("error_data")}})
                continue
            result(i,{"sessionId":"session",**scenario.get("new",{})})
        elif method=="models/list":
            result(i,scenario["list"])
        elif method in ("session/set_config_option","session/set_model"):
            if scenario.get("unsupported"):
                emit({"id":i,"error":{"code":-32601}})
            else:
                result(i,{})
        elif method=="session/prompt":
            if scenario.get("prompt_error"):
                emit({"id":i,"error":{"code":-32000,"message":scenario["prompt_error"]}})
                continue
            if "permissions" in scenario:
                for idx, params in enumerate(scenario["permissions"]):
                    emit({"id":100+idx,"method":"session/request_permission","params":params})
                    log(permission=json.loads(sys.stdin.readline())["result"]["outcome"])
            else:
                emit({"id":99,"method":"session/request_permission"})
                assert json.loads(sys.stdin.readline())["result"]["outcome"]["outcome"]=="cancelled"
            emit({"id":98,"method":"fs/write_text_file"})
            assert json.loads(sys.stdin.readline())["error"]["code"]==-32601
            for text in scenario.get("chunks", ['{"action":"reply",','"reply_text":"verified"}']):
                emit({"method":"session/update","params":{"update":{"sessionUpdate":"agent_message_chunk","content":{"text":text}}}})
            result(i,{"stopReason":"end_turn"})
elif args==["login","status"]:
    print("unknown")
elif MODE=="exit":
    sys.exit(1)
else:
    check_profile()
    pid()
    if MODE=="slow": time.sleep(60)
    if "stream-json" in args:
        for line in sys.stdin:
            log(argv=args,stream=True)
            if scenario.get("stream_error"):
                emit({"type":"error","message":scenario["stream_error"]})
                time.sleep(10)
            emit({"action":"reply","reply_text":str(os.getpid())})
    else:
        sys.stdin.read()
        log(argv=args,stream=False)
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
        if server.server is None:
            transport = httpx.MockTransport(server.in_memory)
            monkeypatch.setattr(
                httpx.AsyncHTTPTransport, "handle_async_request", transport.handle_async_request
            )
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


def test_acp_auth_error_and_recovery(client, tmp_path, user_profile, caplog):
    install(tmp_path)
    r = client.app.state.runtimes["default"]
    model = "gemini-4-neon-high"
    link = ACP | {"reply_model": model, "env_passthrough": ["GEMINI_API_KEY"]}
    assert client.post("/api/agents/agy/link", json=link).is_success
    key = user_profile["GEMINI_API_KEY"]
    scenario(
        tmp_path,
        acp_error=f"Authentication required · {key} · Bearer synthetic-token\nprivate-detail",
        error_data={"upstream": "private-payload"},
        new={
            "models": {"availableModels": [{"modelId": model}]},
            "configOptions": [{"id": "model", "options": [{"value": model}]}],
        },
        chunks=['{"action":"reply","reply_text":"你好，', '在的，请问有什么事？","citations":[]}'],
    )
    assert client.post("/api/agents/agy/start", json={"switch": True}).is_success
    assert client.put(SIM, json={"agent_id": "agy", "reassign": True}).is_success

    async def simulate():
        await r.scheduler.inbound(r.simulator.make(text="你好"), window=0.01)
        await settle(r)

    client.portal.call(simulate)
    failed = item(client, "agy")
    message = failed["link_config"]["last_error"]
    assert failed["status"] == "running" and not item(client, "mock")["link_config"]["last_error"]
    assert "RuntimeError" in message and "ACP 请求失败 · Authentication required" in message
    assert "已脱敏" in message and len(message) <= 400
    audit = client.get("/api/audit")
    assert audit.json()["decisions"][0]["reason_code"] == "AGENT_FAILED"
    assert not audit.json()["outbound"] and "Authentication required" not in audit.text
    for private in (key, "synthetic-token", "private-payload", "private-detail"):
        assert private not in str(failed) + audit.text + caplog.text

    client.portal.call(simulate)
    recovered = item(client, "agy")
    assert recovered["runtime"]["pid"] == failed["runtime"]["pid"]
    assert recovered["link_config"]["last_error"] == ""
    assert r.simulator.history[-1]["text"].endswith("你好，在的，请问有什么事？")
    assert r.audit.recent()["outbound"][0]["model_used"] == model
    config = next(x for x in calls(tmp_path) if x["method"] == "session/set_config_option")
    assert config["params"] == {"sessionId": "session", "configId": "model", "value": model}


@pytest.mark.parametrize(
    "failure,kind",
    [
        ({"chunks": ['{"action":"private-response-body"}']}, "ValidationError"),
        ({"acp_error": {"body": "private-response-body"}}, "RuntimeError"),
        ({"acp_error": 'denied {"body":"private-response-body"}'}, "RuntimeError"),
        ({"acp_error": "denied · PROVIDER_API_KEY=private-response-body"}, "RuntimeError"),
        ({"acp_error": "denied · Authorization: Basic private-response-body"}, "RuntimeError"),
        ({"acp_error": "denied · Cookie: first=one; second=private-response-body"}, "RuntimeError"),
        ({"acp_error": "denied · https://user:private-response-body@example.org"}, "RuntimeError"),
    ],
)
async def test_generation_error_hides_invalid_response(runtime, tmp_path, failure, kind):
    install(tmp_path)
    host = runtime.hosting
    await host.link("agy", AgentLinkInput(**ACP))
    scenario(tmp_path, **failure)
    await host.start("agy", switch=True)
    events = asyncio.Queue()
    runtime.clients.add(events)
    with pytest.raises(HostingError):
        await host.generate_for_role("recall", req())
    message = host.item("agy")["link_config"]["last_error"]
    assert events.get_nowait()["last_error"] == message
    assert kind in message and "private-response-body" not in message
    runtime.clients.remove(events)


async def test_oneshot_failure_and_recovery_events(runtime, tmp_path):
    install(tmp_path, mode="exit")
    host = runtime.hosting
    await host.link("agy", AgentLinkInput(**CLI))
    await host.start("agy", switch=True)
    events = asyncio.Queue()
    runtime.clients.add(events)
    with pytest.raises(RuntimeError):
        await host.generate("agy", req())
    failed = events.get_nowait()
    assert failed["type"] == "agent_state" and failed["agent_id"] == "agy"
    assert "退出码 1" in failed["last_error"] == host.item("agy")["link_config"]["last_error"]
    install(tmp_path)
    assert (await host.generate("agy", req())).reply_text == "single"
    assert events.get_nowait()["last_error"] == host.item("agy")["link_config"]["last_error"] == ""
    runtime.clients.remove(events)


@pytest.mark.parametrize("link", [ACP, STREAM, CLI])
async def test_generation_timeout_preserves_cause(runtime, tmp_path, link):
    install(tmp_path, mode="slow")
    host = runtime.hosting
    await host.link("agy", AgentLinkInput(**link, timeout_sec=0.2))
    scenario(tmp_path, acp_delay=10)
    await host.start("agy", switch=True)
    host.bind_connector("simulator", "agy", reassign=True)
    await runtime.scheduler.inbound(runtime.simulator.make(text="hi"), window=0.01)
    if link != CLI:
        handle = host._handles["agy"]
        await wait_until(handle.transport.lock.locked)
        queued = runtime.simulator.make(text="hi", conversation_id="queued")
        await runtime.scheduler.inbound(queued, window=0.01)
        await wait_until(lambda: len(handle.requests) == 2)
    await settle(runtime)
    if link != CLI:
        await wait_until(lambda: host.item("agy")["status"] == "error")
    error = host.item("agy")["link_config"]["last_error"]
    assert "TimeoutError" in error and "超时" in error
    audit = runtime.audit.recent()
    outcomes = [
        (d["outcome"], d["reason_code"]) for d in audit["decisions"] if d["stage"] == "generate"
    ]
    assert outcomes == [("FAILED", "AGENT_FAILED")] * (1 if link == CLI else 2)
    assert not audit["outbound"]


@pytest.mark.parametrize("link", [ACP, STREAM])
async def test_queued_role_requests_return_502_after_timeout(tmp_path, link):
    install(tmp_path, mode="slow")
    app = create_app()
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as api,
    ):
        host = app.state.runtimes["default"].hosting
        await host.link("agy", AgentLinkInput(**link, timeout_sec=0.2))
        scenario(tmp_path, acp_delay=10)
        await host.start("agy", switch=True)
        handle = host._handles["agy"]
        first = asyncio.create_task(host.generate("agy", req()))
        await wait_until(handle.transport.lock.locked)
        queued = asyncio.gather(
            api.post("/api/knowledge/recall", json={"query": "test"}),
            api.post("/api/context/curate", json={"source_text": "test"}),
        )
        await wait_until(lambda: len(handle.requests) == 3)
        with pytest.raises(TimeoutError):
            await first
        for response, role in zip(await queued, ("recall", "graph"), strict=True):
            failure = error(response, "AGENT_GENERATION_FAILED", 502)
            assert failure["model_role"] == role and failure["agent_id"] == "agy"
        await wait_until(lambda: host.item("agy")["status"] == "error")
        assert host.item("agy")["link_config"]["last_error"] == "TimeoutError · Agent 生成超时"


async def test_acp_takeover_does_not_reuse_previous_error(runtime, tmp_path):
    install(tmp_path)
    host = runtime.hosting
    await host.link("agy", AgentLinkInput(**ACP))
    scenario(tmp_path, acp_error="Authentication required", acp_delay=0.2)
    await host.start("agy", switch=True)
    host.bind_connector("simulator", "agy", reassign=True)
    with pytest.raises(RuntimeError, match="Authentication required"):
        await host.generate("agy", req())
    assert "Authentication required" in host.item("agy")["link_config"]["last_error"]
    await runtime.scheduler.inbound(runtime.simulator.make(text="hello"), window=0.01)
    await wait_until(host._handles["agy"].transport.lock.locked)
    await runtime.scheduler.inbound(runtime.simulator.make(action="read"))
    await settle(runtime)
    await wait_until(lambda: host.item("agy")["status"] == "error")
    message = host.item("agy")["link_config"]["last_error"]
    assert "Authentication required" not in message and "退出" in message
    assert not runtime.audit.recent()["outbound"]


async def test_closing_cli_rejects_new_graph_child_and_preserves_failure(runtime, tmp_path):
    install(tmp_path)
    host = runtime.hosting
    await host.link("agy", AgentLinkInput(**STREAM, reply_model="reply", graph_model="graph"))
    scenario(tmp_path, stream_error="private-response-body")
    await host.start("agy", switch=True)
    handle = host._handles["agy"]
    first = asyncio.create_task(host.generate("agy", req()))
    await wait_until(lambda: handle.transport.worker is None)
    graph = asyncio.create_task(runtime.curate_graph("test"))
    with pytest.raises(RuntimeError, match="底座返回错误"):
        await first
    with pytest.raises(HostingError) as failure:
        await graph
    assert failure.value.status_code == 502 and failure.value.code == "AGENT_GENERATION_FAILED"
    assert [call["stream"] for call in calls(tmp_path)] == [True]
    await wait_until(lambda: host.item("agy")["status"] == "error")
    assert host.item("agy")["link_config"]["last_error"] == "RuntimeError · 底座返回错误"


async def test_watchdog_release_fails_pending_roles_and_im(runtime, tmp_path):
    install(tmp_path, mode="slow")
    host = runtime.hosting
    await host.link("agy", AgentLinkInput(**STREAM))
    await host.start("agy", switch=True)
    host.bind_connector("simulator", "agy", reassign=True)
    handle = host._handles["agy"]
    # Hold the queue until the watchdog, rather than a turn, observes the exit.
    async with handle.transport.lock:
        recall = asyncio.create_task(runtime.recall_knowledge("test"))
        await runtime.scheduler.inbound(runtime.simulator.make(text="hi"), window=0.01)
        await wait_until(lambda: len(handle.requests) == 2)
        os.kill(handle.transport.pid, signal.SIGKILL)
        await wait_until(lambda: handle.stopping)
    with pytest.raises(HostingError) as failure:
        await recall
    assert failure.value.status_code == 502 and failure.value.code == "AGENT_GENERATION_FAILED"
    await settle(runtime)
    assert runtime.audit.recent()["decisions"][0]["reason_code"] == "AGENT_FAILED"
    assert not runtime.audit.recent()["outbound"]
    await wait_until(lambda: host.item("agy")["status"] == "error")
    assert "退出码" in host.item("agy")["link_config"]["last_error"]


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


def test_independent_start_and_switch_failure(client, tmp_path):
    install(tmp_path, help_text="--input-format stream-json", mode="exit")
    path = "/api/agents/agy"
    error(client.post(path + "/start", json={"switch": True}), "AGENT_NOT_LINKED")
    assert client.post("/api/agents/mock/start").json()["already_running"]
    client.post(path + "/link", json=STREAM)
    fail = error(client.post(path + "/start"), "AGENT_START_FAILED", 502)
    assert fail["previous_agent_id"] is None and item(client, "mock")["status"] == "running"
    fail = error(client.post(path + "/start", json={"switch": True}), "AGENT_START_FAILED", 502)
    assert fail["agent_status"] == "error" and fail["previous_agent_id"] == "mock"
    assert item(client, "mock")["status"] == "linked_stopped"
    assert client.get("/api/agents").json()["active_agent"] is None


async def test_concurrent_start_is_idempotent_per_agent(runtime, tmp_path):
    install(tmp_path, "codex", "exec --json")
    host = runtime.hosting
    await host.link("codex", AgentLinkInput(**CLI))
    await host.stop("mock")
    results = await asyncio.gather(
        *(host.start(aid) for aid in ["mock", "codex"] * 5), return_exceptions=True
    )
    assert sum(r["already_running"] for r in results) == 8
    assert {r["agent_id"] for r in host.store.running_agents()} == {"mock", "codex"}
    assert len(host.running_agents()) == 2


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
        error(
            client.put(path, json={"agent_id": "codex", "reassign": False}), "CONNECTOR_ALREADY_BOUND"
        )["current_agent_id"]
        == "agy"
    )
    changed = client.put(path, json={"agent_id": "codex"}).json()
    assert changed["previous_agent_connectors"] == ["feishu"]
    assert changed["agent_connectors"] == ["dingtalk"]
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
        assert db.execute("PRAGMA user_version").fetchone()[0] == 5
        assert store.configs()["agy"]["reply_model"] == "custom"
        assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        db.execute("PRAGMA user_version=6")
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
        assert [call["path"] for call in ma.calls[-4:]] == [
            "/access",
            "/agents",
            f"/agents/{ma.agent}",
            "/session-modes",
        ]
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
    assert len(client.post(MA + "/start").json()["running_agents"]) == 2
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
    assert events["params"]["cursor"] == "5"
    assert bool(ma.matching("/events/stream")) == sse
    assert (await runtime.hosting.generate(MA_ID, req())).reply_text == "第1轮"
    assert len(ma.sessions) == 2 and not ma.matching("/cancel")


async def test_ma_reply_model_change_keeps_remote_session(runtime, ma):
    await start_ma(runtime, ma, reply_model="pro", graph_model="flash")
    # The session can use a newer Agent version than the one seen at startup.
    ma.agent_mode = "flash"
    ma.message_id = None
    first = await runtime.hosting.generate(MA_ID, req())
    assert first.reply_text == "第1轮" and first.diagnostics["configured_model"] == "pro"
    assert first.model_used == first.diagnostics["model"] == first.diagnostics["model_used"] == "flash"
    await runtime.hosting.update_models(MA_ID, reply_model="flash")
    second = await runtime.hosting.generate(MA_ID, req())
    assert second.reply_text == "第2轮" and second.diagnostics["configured_model"] == "flash"
    assert second.model_used == "flash"
    (create,) = ma.matching("/sessions")
    assert {"model", "model_mode", "mode"}.isdisjoint(create["body"])
    (sid,) = ma.sessions
    (followup,) = ma.matching("/prompt")
    assert followup["path"] == f"/sessions/{sid}/prompt"
    assert set(followup["body"]) == {"text"}


async def test_ma_unknown_session_mode_does_not_report_configured_model(runtime, ma):
    await start_ma(runtime, ma, reply_model="pro")
    for session, mode in (("missing", None), ("invalid", 123), ("secret", ma.token)):
        ma.agent_mode = mode
        answer = await runtime.hosting.generate(MA_ID, req(session))
        assert answer.reply_text == "第1轮"
        assert answer.diagnostics["configured_model"] == "pro"
        assert (
            answer.model_used == answer.diagnostics["model"] == answer.diagnostics["model_used"] == ""
        )
        assert ma.token not in answer.model_dump_json()


@pytest.mark.parametrize("field", ["model", "model_mode", "mode"])
async def test_ma_session_validation_error_is_safe_and_actionable(runtime, ma, monkeypatch, field):
    await start_ma(runtime, ma)
    route = ma.route

    def reject(method, path, params, body, key):
        if path != "/sessions":
            return route(method, path, params, body, key)
        # Simulate a bad submission and an upstream error echoing the credential.
        body[field] = {"mode": "pro"} if field == "model" else "pro"
        status, error = route(method, path, params, body, key)
        # Put the token across the 160-character display limit.
        error["message"] = (error["message"] + "\r\n").ljust(140, "x") + ma.token + "y" * 200
        error["trace_id"] = ma.token
        return status, error

    monkeypatch.setattr(ma, "route", reject)
    with pytest.raises(MAOpenAPIError) as caught:
        await runtime.hosting.generate(MA_ID, req())
    exc = caught.value
    assert exc.status == 422 and exc.code == "VALIDATION_ERROR"
    expected = "must be omitted" if field == "mode" else f"unknown field {field}"
    assert f"HTTP 422，VALIDATION_ERROR：{expected}" in str(exc)
    assert len(str(exc)) <= 400 and "\n" not in str(exc) and "\r" not in str(exc)
    assert "[已脱敏]" in str(exc) and len(str(exc).partition("：")[2].removesuffix("）")) <= 160
    saved = runtime.hosting.item(MA_ID)["link_config"]["last_error"]
    assert str(exc) in saved and ma.token[:10] not in str(exc) + exc.trace_id + saved


def test_ma_smoke_test_reports_session_mode_and_filters_server_error(client, ma, monkeypatch):
    ma.agent_mode = "flash"
    assert client.post(MA + "/link", json=ma.link | {"reply_model": "pro"}).is_success
    result = client.post(MA + "/test").json()
    assert result["ok"] and result["model_used"] == "flash"
    route = ma.route

    def unavailable(method, path, params, body, key):
        if path == "/sessions":
            return 503, {"code": f"UNAVAILABLE\r\n{ma.token}", "message": {"detail": "private"}}
        return route(method, path, params, body, key)

    monkeypatch.setattr(ma, "route", unavailable)
    failed = client.post(MA + "/test").json()
    assert not failed["ok"] and "HTTP 503，UNAVAILABLE" in failed["error"]
    assert ma.token not in failed["error"] and "private" not in failed["error"]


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
    if operation == "timeout":
        assert "超时" in runtime.hosting.item(MA_ID)["link_config"]["last_error"]


@pytest.mark.parametrize("during_submit", [False, True])
async def test_ma_timeout_preserves_unconfirmed_cancel_warning(runtime, ma, during_submit):
    ma.mode = "slow"
    ma.cancel_status = 503
    await start_ma(runtime, ma)
    host = runtime.hosting
    # The turn deadline can expire before the HTTP request's own timeout.
    host._handles[MA_ID].transport.timeout_sec = 0.2
    if during_submit:
        ma.submit_delay = 0.4
    await runtime.scheduler.inbound(runtime.simulator.make(text="hi"), window=0.01)
    await settle(runtime)
    assert len(ma.matching("/cancel")) == 1
    message = host.item(MA_ID)["link_config"]["last_error"]
    assert "远端轮次取消未确认，请在千问办公核对" in message and ma.token not in message
    assert runtime.audit.recent()["decisions"][0]["reason_code"] == "AGENT_FAILED"
    assert not runtime.audit.recent()["outbound"]
    ma.mode = "reply"
    ma.submit_delay = 0
    assert (await host.generate(MA_ID, req())).reply_text
    assert not host.item(MA_ID)["link_config"]["last_error"]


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
    assert "MAOpenAPIError" in message and ma.token not in message
    if case == "archived":
        assert "归档" in message


@pytest.mark.parametrize("role", ["reply", "recall"])
async def test_cli_takeover_rotates_without_false_crash(tmp_path, runtime, role):
    install(tmp_path, help_text="--input-format stream-json", mode="slow")
    host = runtime.hosting
    await host.link("agy", AgentLinkInput(**STREAM))
    await host.start("agy", switch=True)
    pid = host.active_agent()["pid"]
    task = asyncio.create_task(
        host.generate("agy", req()) if role == "reply" else host.generate_for_role(role, req())
    )
    await wait_until(host._handles["agy"].transport.lock.locked)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    gone(pid)
    current = host.active_agent()
    assert current["id"] == "agy" and current["pid"] != pid
    assert not host.item("agy")["link_config"]["last_error"]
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


# v1.2 model discovery and routing. Only the fake executable sees these fixtures.
def scenario(tmp_path, name="agy", **values):
    (tmp_path / (name + ".json")).write_text(json.dumps(values))


def calls(tmp_path, name="agy"):
    return [json.loads(line) for line in (tmp_path / (name + ".calls")).read_text().splitlines()]


def empty_catalog(catalog, status):
    assert catalog["available_models"] == []
    assert catalog["model_list_source"] == "unavailable"
    assert catalog["model_list_status"] == status
    assert catalog["recommended_reply_model"] is catalog["recommended_graph_model"] is None
    assert "手动输入" in catalog["model_list_message"]


def catalog_ids(catalog, source):
    assert catalog["model_list_status"] == "ok"
    assert catalog["model_list_source"] == source
    ids = [m["id"] for m in catalog["available_models"]]
    assert catalog["recommended_reply_model"] in ids
    assert catalog["recommended_graph_model"] in ids
    return ids


@pytest.fixture
def user_profile(tmp_path, monkeypatch):
    profile = {
        "HOME": str(tmp_path),
        "PATH": str(tmp_path),
        "LANG": "en_US.UTF-8",
        "HTTPS_PROXY": "http://127.0.0.1:3141",
        "http_proxy": "http://127.0.0.1:3142",
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_DATA_HOME": str(tmp_path / "data"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "XDG_STATE_HOME": str(tmp_path / "state"),
        "CODEX_HOME": str(tmp_path / "custom-codex"),
        "CLAUDE_CONFIG_DIR": str(tmp_path / "claude"),
        "HERMES_HOME": str(tmp_path / "hermes"),
        "OPENCODE_CONFIG": str(tmp_path / "opencode.json"),
        "OPENCODE_CONFIG_DIR": str(tmp_path / "opencode"),
        "GEMINI_API_KEY": "synthetic-opaque-key",
        "TEST_PASSTHROUGH": "allowed",
    }
    for key, value in profile.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("OPENAI_API_KEY", "unrelated-provider")
    monkeypatch.setenv("MA_WORKSPACE_TOKEN", "unrelated-workspace")
    monkeypatch.setenv("TEST_UNRELATED", "excluded")
    return {
        **profile,
        "OPENAI_API_KEY": None,
        "MA_WORKSPACE_TOKEN": None,
        "TWINFORGE_HOME": None,
        "TEST_UNRELATED": None,
    }


@pytest.mark.parametrize(
    "aid,link,source",
    [("agy", ACP, "acp_protocol"), ("agy", ACP, "cli_command"), ("opencode", CLI, "cli_command")],
)
async def test_model_discovery_user_profile(runtime, tmp_path, user_profile, aid, link, source):
    install(tmp_path, aid)
    scenario(
        tmp_path,
        aid,
        profile={**user_profile, "GEMINI_API_KEY": None},
        new={"availableModels": ["profile/model"]},
        acp_error="Authentication required" if source == "cli_command" else None,
        output="profile/model\tModel",
    )
    host = runtime.hosting
    config = AgentLinkInput(**link, env_passthrough=["TEST_PASSTHROUGH"])
    for action in (host.verify, host.link):
        result = await action(aid, config)
        assert catalog_ids(result["model_catalog"], source) == ["profile/model"]
    assert catalog_ids(await host.get_models(aid, refresh=True), source) == ["profile/model"]
    folder = host.probe.folder / aid / "im_reply"
    isolated = environment(folder, config.env_passthrough)
    assert isolated["HOME"] == str(folder) and isolated["CODEX_HOME"] == str(folder / ".codex")
    assert isolated["XDG_CONFIG_HOME"] == str(folder / ".config")
    assert "XDG_DATA_HOME" not in isolated and "XDG_CACHE_HOME" not in isolated


@pytest.mark.parametrize("link", [ACP, CLI, STREAM])
@pytest.mark.parametrize("custom_workdir", [False, True])
async def test_hosted_profile_and_workdir(runtime, tmp_path, user_profile, link, custom_workdir):
    install(tmp_path)
    host = runtime.hosting
    workdir = ""
    passthrough = ["GEMINI_API_KEY", "TEST_PASSTHROUGH"]
    if custom_workdir:
        folder = tmp_path / "custom-workdir"
        folder.mkdir()
        workdir = str(folder)
        passthrough = []
        user_profile.update(GEMINI_API_KEY=None, TEST_PASSTHROUGH=None)
    config = AgentLinkInput(
        **link, env_passthrough=passthrough, workdir=workdir, reply_model="r", graph_model="g"
    )
    await host.link("agy", config)
    cwd = workdir or str(runtime.folder / "runtime" / "agy" / "im_reply")
    scenario(tmp_path, profile=user_profile, cwd=cwd)
    await host.start("agy", switch=True)
    assert (await host.generate("agy", req())).model_used == "r"
    if link == ACP:
        new = next(call for call in calls(tmp_path) if call["method"] == "session/new")
        assert new["params"]["cwd"] == cwd
    if link == STREAM:
        assert (await host.generate_for_role("graph", req())).model_used == "g"
        assert [call["stream"] for call in calls(tmp_path)] == [True, False]


def test_model_discovery_timeout_overrides(monkeypatch):
    assert _discovery_timeout("cli") == 20
    assert _discovery_timeout("acp") == 12
    monkeypatch.setenv("TWINFORGE_MODEL_DISCOVERY_TIMEOUT", "25.5")
    assert _discovery_timeout("cli") == _discovery_timeout("acp") == 25.5
    monkeypatch.setenv("TWINFORGE_CLI_MODEL_DISCOVERY_TIMEOUT", "30")
    assert _discovery_timeout("cli") == 30 and _discovery_timeout("acp") == 25.5
    monkeypatch.setenv("TWINFORGE_ACP_MODEL_DISCOVERY_TIMEOUT", "18")
    assert _discovery_timeout("cli") == 30 and _discovery_timeout("acp") == 18


@pytest.mark.parametrize("value", ["", "bad", "0", "-2", "NaN", "inf"])
def test_invalid_model_discovery_timeout(monkeypatch, value):
    monkeypatch.setenv("TWINFORGE_MODEL_DISCOVERY_TIMEOUT", value)
    assert _discovery_timeout("cli") == 20 and _discovery_timeout("acp") == 12
    monkeypatch.setenv("TWINFORGE_MODEL_DISCOVERY_TIMEOUT", "30")
    for protocol in ("CLI", "ACP"):
        monkeypatch.setenv(f"TWINFORGE_{protocol}_MODEL_DISCOVERY_TIMEOUT", value)
    assert _discovery_timeout("cli") == 20 and _discovery_timeout("acp") == 12


async def test_model_discovery_dual_timeout_and_cleanup(tmp_path, monkeypatch):
    binary = install(tmp_path)
    scenario(tmp_path, acp_delay=10, cli_delay=10, output="too-late\tModel")
    monkeypatch.setenv("TWINFORGE_MODEL_DISCOVERY_TIMEOUT", "0.3")
    async with asyncio.timeout(5):
        result = await discover_models(
            "agy", "acp", binary=binary, acp_command=[binary, "acp"], cwd=tmp_path
        )
    empty_catalog(result.model_dump(), "error")
    assert "ACP 模型查询超时" in result.model_list_message
    assert "CLI 模型查询超时" in result.model_list_message
    pids = {call["pid"] for call in calls(tmp_path)}
    assert len(pids) == 2
    for pid in pids:
        gone(pid)


@pytest.mark.parametrize(
    "acp_error,cli_error,acp_reason,cli_reason",
    [
        (
            "Authentication required",
            "Please sign in to view available models.",
            "ACP 认证失败",
            "CLI 未登录",
        ),
        ("Unauthorized", "unknown command", "ACP 认证失败", "CLI 不支持"),
        ("denied", "exit", "ACP 模型查询失败", "CLI 模型查询命令执行失败"),
    ],
)
def test_model_discovery_dual_failure(
    client, tmp_path, caplog, acp_error, cli_error, acp_reason, cli_reason
):
    install(tmp_path)
    private = "synthetic-diagnostic-only"
    scenario(
        tmp_path, acp_error=f"{acp_error} {private}", output="", stderr=f"{cli_error} {private}", exit=1
    )
    response = client.post("/api/agents/agy/link", json=ACP)
    catalog = response.json()["model_catalog"]
    empty_catalog(catalog, "error")
    message = catalog["model_list_message"]
    assert acp_reason in message and cli_reason in message and len(message) <= 240
    assert private not in response.text and private not in caplog.text
    folder = client.app.state.runtimes["default"].folder
    assert all(private.encode() not in file.read_bytes() for file in folder.glob("runtime.db*"))


@pytest.mark.parametrize(
    "text,code",
    [
        ("LOGIN required", 1),
        ("not logged in", 1),
        ("请先登录", 1),
        ("Unauthorized", 0),
        ("Loading...\n\033[31mUnauthorized\033[0m", 0),
    ],
)
async def test_model_discovery_auth_on_stdout(tmp_path, text, code):
    binary = install(tmp_path, "opencode")
    scenario(tmp_path, "opencode", output=text, exit=code)
    result = await discover_models("opencode", "cli", binary=binary, cwd=tmp_path)
    empty_catalog(result.model_dump(), "error")
    assert "CLI 未登录或需要认证" in result.model_list_message


async def test_model_discovery_partial_provider_auth_warning(tmp_path):
    binary = install(tmp_path, "opencode")
    scenario(tmp_path, "opencode", output="configured/model", stderr="Other provider: please login")
    result = await discover_models("opencode", "cli", binary=binary, cwd=tmp_path)
    assert catalog_ids(result.model_dump(), "cli_command") == ["configured/model"]


async def test_inspect_command_devnull_and_drains_past_output_limit(tmp_path):
    script = """
import os, sys
assert os.path.samefile(0, os.devnull)
sys.stdout.write("x" * 3_000_000)
sys.stderr.write("y" * 3_000_000 + "tail")
"""
    ok, text, err = await inspect_command([sys.executable, "-c", script], tmp_path, {}, limit=64)
    assert ok and len(text) < 9000 and err.endswith("tail")


@pytest.mark.parametrize(
    "field", ["models", "availableModels", "configOptions", "caps", "list", "fallback"]
)
def test_t33_acp_discovery(tmp_path, field):
    install(tmp_path)
    choices = [{"modelId": "unit-pro", "name": "综合"}, {"id": "unit-lite", "label": "快速"}]
    config = {
        "category": "model",
        "id": "engine",
        "currentValue": "unit-pro",
        "options": [{"value": "unit-pro", "name": "综合"}, {"value": "unit-lite", "name": "快速"}],
    }
    capabilities = {"availableModels": choices, "currentModelId": "unit-pro"}
    fixture = {
        "models": {"initialize": {"models": capabilities}},
        "availableModels": {"new": capabilities},
        "configOptions": {"new": {"configOptions": [{"id": "style", "options": ["ignore"]}, config]}},
        "caps": {"initialize": {"agentCapabilities": {"models": choices}}},
        "list": {"initialize": {"agentCapabilities": {"listModels": True}}, "list": {"items": choices}},
        "fallback": {"output": "unit-pro\t综合\nunit-lite\t快速"},
    }
    scenario(tmp_path, **fixture[field])
    with TestClient(create_app()) as c:
        result = c.get("/api/agents/agy/models").json()
        source = "cli_command" if field == "fallback" else "acp_protocol"
        assert catalog_ids(result, source) == ["unit-pro", "unit-lite"]
        assert result["recommended_reply_model"] == "unit-pro"
        assert result["recommended_graph_model"] == "unit-lite"
        first = result["available_models"][0]
        assert first["label"] == "综合" and first["raw_source"] == source
        if field in ("models", "availableModels", "configOptions"):
            assert first["is_default"]
        assert not item(c, "agy")["linked"]
        for call in calls(tmp_path):
            gone(call["pid"])
        scenario(tmp_path, output="")
        empty_catalog(c.get("/api/agents/agy/models?refresh=true").json(), "empty")


def test_t34_agy_tsv_proxy_and_redaction(tmp_path, monkeypatch):
    install(tmp_path, help_text="models")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:3141")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:3142")
    monkeypatch.setenv("GEMINI_API_KEY", "opaque-synthetic-value")
    scenario(
        tmp_path,
        profile={
            "HOME": str(tmp_path),
            "XDG_CONFIG_HOME": None,
            "XDG_DATA_HOME": None,
            "XDG_CACHE_HOME": None,
            "CLAUDE_CONFIG_DIR": None,
            "HERMES_HOME": None,
        },
        check_proxy=True,
        stderr="not-a-model\tprivate",
        output=(
            'Fetching available models...\n\nLoading...\n{"ignored":true}\nmodel_id\tdisplay_name\n'
            "other\t一般\n\033[32mtest-pro\033[0m\t旗舰\topaque-synthetic-value\n"
            "test-mini\t即答\ninvalid id\t跳过\ntest-mini\t重复\nopaque-synthetic-value\t忽略\n"
        ),
    )
    with TestClient(create_app()) as c:
        res = c.get("/api/agents/agy/models")
        assert "opaque-synthetic-value" not in res.text
        assert catalog_ids(res.json(), "cli_command") == ["other", "test-pro", "test-mini"]
        assert res.json()["recommended_reply_model"] == "test-pro"
        assert res.json()["recommended_graph_model"] == "test-mini"
        assert res.json()["available_models"][1]["description"] == "[已脱敏]"
        gone(calls(tmp_path)[0]["pid"])


@pytest.mark.parametrize("location", ["HOME", "CODEX_HOME", "override"])
def test_t35_codex_real_cache_and_command(tmp_path, monkeypatch, location):
    install(tmp_path, "codex", "exec")
    if location == "HOME":
        monkeypatch.delenv("CODEX_HOME")
        cache = tmp_path / ".codex" / "models_cache.json"
    else:
        cache = tmp_path / "custom" / "models_cache.json"
        if location == "override":
            monkeypatch.setenv("TWINFORGE_CODEX_MODELS_CACHE", str(cache))
        else:
            monkeypatch.setenv("CODEX_HOME", str(cache.parent))
    cache.parent.mkdir()
    cache.write_text(
        json.dumps(
            {
                "models": [
                    {"slug": "without-order"},
                    {"slug": "unit-fast", "priority": 11},
                    {"slug": "hidden", "priority": 0, "visibility": "hide"},
                    {"slug": "off", "supported_in_api": False},
                    {"slug": "unit-pro", "priority": 2, "description": "说明", "display_name": "综合"},
                    {"slug": "same-priority", "priority": 11},
                ]
            }
        )
    )
    path = "/api/agents/codex/models?refresh=true"
    with TestClient(create_app()) as c:
        result = c.get(path).json()
        assert catalog_ids(result, "cli_local_cache") == [
            "unit-pro",
            "unit-fast",
            "same-priority",
            "without-order",
        ]
        first = result["available_models"][0]
        assert first["description"] == "说明" and first["label"] == "综合"
        cache.write_text("{")
        empty_catalog(c.get(path).json(), "error")
        cache.write_text('{"models":[{"slug":"off","visibility":"hide"}]}')
        empty_catalog(c.get(path).json(), "empty")
        cache.unlink()
        empty_catalog(c.get(path).json(), "unsupported")
        scenario(tmp_path, "codex", output='{"models":[{"slug":"command-pro"}]}')
        assert catalog_ids(c.get(path).json(), "cli_command") == ["command-pro"]


@pytest.mark.parametrize("aid", ["claude-code", "hermes", "dsh", "codebuddy", "qoder"])
def test_t36_unsupported_cli_and_custom_models(tmp_path, aid):
    binary = "claude" if aid == "claude-code" else aid
    install(tmp_path, binary, "--help\n--model MODEL")
    scenario(tmp_path, binary, output="should-not-query")
    base = "/api/agents/" + aid
    with TestClient(create_app()) as c:
        linked = c.post(base + "/link", json=CLI | {"reply_model": "custom/reply@v2"}).json()
        empty_catalog(linked["model_catalog"], "unsupported")
        assert not (tmp_path / (binary + ".calls")).exists()
        changed = c.patch(base + "/models", json={"graph_model": "custom/graph+low"}).json()
        assert changed["reply_model"] == "custom/reply@v2"
        assert changed["graph_model"] == "custom/graph+low"
        assert not changed["synced_to_runtime"]
        install(tmp_path, binary, "--list-models")
        scenario(tmp_path, binary, output='{"items":[{"id":"discovered"}]}')
        assert catalog_ids(c.get(base + "/models?refresh=true").json(), "cli_command") == ["discovered"]
        assert calls(tmp_path, binary)[0]["query"] == ["--list-models"]


def test_t36_opencode_formats_and_errors(tmp_path):
    install(tmp_path, "opencode", "models")
    with TestClient(create_app()) as c:
        path = "/api/agents/opencode/models?refresh=true"
        for output in ("Fetching...\nModels:\nv/a\nv/b\nv/b", '["v/a","v/b"]', "v/a\tA\nv/b\tB"):
            scenario(tmp_path, "opencode", output=output)
            assert catalog_ids(c.get(path).json(), "cli_command") == ["v/a", "v/b"]
        scenario(tmp_path, "opencode", output="", stderr="ignore/me")
        empty_catalog(c.get(path).json(), "empty")
        scenario(tmp_path, "opencode", output="ignore/me", exit=1)
        empty_catalog(c.get(path).json(), "error")


def test_t37_ma_real_modes_merge_and_fail_closed(client, ma, monkeypatch, caplog):
    ma.agent_mode = "dedicated"
    ma.modes[0]["description"] = ma.token
    ma.modes.append({"mode": ma.token, "name": "invalid"})
    path = MA + "/models?refresh=true"
    link = client.post(MA + "/link", json=ma.link)
    assert ma.token not in link.text
    catalog = link.json()["model_catalog"]
    assert catalog_ids(catalog, "ma_openapi_session_modes") == ["performance", "fast", "dedicated"]
    mode = catalog["available_models"][-1]
    assert mode["is_default"] and mode["raw_source"] == "ma_openapi_agent"
    assert ma.matching("/session-modes")[-1]["method"] == "GET"
    assert not ma.matching("/sessions")
    ma.modes_status = 404
    assert catalog_ids(client.get(path).json(), "ma_openapi_agent") == ["dedicated"]
    ma.modes_status = 200
    ma.modes = []
    ma.agent_mode = ""
    empty_catalog(client.get(path).json(), "empty")
    ma.modes_status = 401
    ma.agent_mode = "must-not-fall-back"
    empty_catalog(client.get(path).json(), "error")
    res = client.patch(MA + "/models", json={"graph_model": ma.token})
    assert res.status_code == 422 and ma.token not in res.text
    monkeypatch.delenv("MA_TEST_TOKEN")
    empty_catalog(client.get(path).json(), "error")
    assert ma.token not in caplog.text
    assert ma.token not in client.get(MA).text
    assert not any(
        ma.token.encode() in f.read_bytes()
        for f in client.app.state.runtimes["default"].folder.glob("runtime.db*")
    )
    demo = client.get("/api/agents/mock/models").json()
    assert catalog_ids(demo, "mock_demo") == ["mock-flagship", "mock-fast"]


def test_t38_verify_link_refresh_and_restart(tmp_path):
    install(tmp_path, help_text="models")
    base = "/api/agents/agy"
    scenario(tmp_path, output="initial\t初始")
    with TestClient(create_app()) as c:
        check = c.post(base + "/verify", json=CLI).json()
        assert catalog_ids(check["model_catalog"], "cli_command") == ["initial"]
        assert c.get(base).json()["model_catalog"] is None
        scenario(tmp_path, output="second\t二")
        linked = c.post(base + "/link", json=CLI | {"model": "legacy"}).json()
        assert catalog_ids(linked["model_catalog"], "cli_command") == ["second"]
        assert linked["agent"]["model_catalog"]["available_models_count"] == 1
        assert linked["agent"]["reply_model"] == "legacy"
        scenario(tmp_path, output="third\t三")
        for _ in range(2):
            hit = c.get(base + "/models?refresh=false").json()
            assert hit["cached"] and catalog_ids(hit, "cli_command") == ["second"]
        assert len(calls(tmp_path)) == 2
        refreshed = c.get(base + "/models?refresh=true").json()
        assert not refreshed["cached"] and catalog_ids(refreshed, "cli_command") == ["third"]
        assert len(calls(tmp_path)) == 3
        c.post("/api/agents/probe")
        assert not c.get(base + "/models").json()["cached"]
        scenario(tmp_path, output="fourth\t四")
        edit = c.put(base + "/link", json=CLI | {"reply_model": "r", "graph_model": "g"}).json()
        assert catalog_ids(edit["model_catalog"], "cli_command") == ["fourth"]
        assert edit["agent"]["link_config"]["model"] == "r"
    scenario(tmp_path, output="fifth\t五")
    with TestClient(create_app()) as c:
        assert item(c, "agy")["model_catalog"]["recommended_reply_model"] == "fourth"
        cold = c.get(base + "/models").json()
        assert not cold["cached"] and catalog_ids(cold, "cli_command") == ["fifth"]
        assert c.delete(base + "/link").status_code == 200
        assert not c.get(base + "/models").json()["cached"]


@pytest.mark.parametrize("partial", [False, True])
def test_t39_migrate_v2_repeat(tmp_path, partial):
    with sqlite3.connect(tmp_path / "runtime.db") as db:
        db.executescript(SCHEMA_V2)
        db.execute("PRAGMA user_version=2")
        db.execute("""INSERT INTO agent_configs(agent_id,status,protocol,model,linked_at,updated_at_ms)
                    VALUES ('agy','linked_stopped','acp','legacy-pro',1,1)""")
        if partial:
            db.execute("ALTER TABLE agent_configs ADD COLUMN graph_model TEXT NOT NULL DEFAULT ''")
    db.close()
    store = HostingStore(tmp_path, "default")
    with store.write() as db:
        _migrate_v3(db)
        assert db.execute("PRAGMA user_version").fetchone()[0] == 5
    row = store.configs()["agy"]
    assert row["reply_model"] == row["model"] == "legacy-pro"
    assert row["graph_model"] == "" and row["model_catalog"] == {}
    store.update_models("agy", "new-pro", "new-lite")
    with store.write() as db:
        _migrate_v3(db)
    row = HostingStore(tmp_path, "default").configs()["agy"]
    assert row["reply_model"] == row["model"] == "new-pro" and row["graph_model"] == "new-lite"


def test_t40_patch_validation_persistence_and_error(tmp_path):
    install(tmp_path, mode="exit")
    base = "/api/agents/agy"
    with TestClient(create_app()) as c:
        error(c.patch(base + "/models", json={"reply_model": "test"}), "AGENT_NOT_LINKED")
        error(c.get("/api/agents/missing/models"), "UNKNOWN_AGENT", 404)
        error(c.get("/api/agents/missing"), "UNKNOWN_AGENT", 404)
        assert c.post(base + "/link", json=STREAM).is_success
        for invalid in (
            {},
            {"model": "invalid"},
            {"reply_model": None},
            {"reply_model": "sk-synthetic-credential"},
            {"graph_model": "-m"},
            {"graph_model": "Bearer synthetic-credential"},
        ):
            res = c.patch(base + "/models", json=invalid)
            assert res.status_code == 422 and "synthetic-credential" not in res.text
        update = c.patch(base + "/models", json={"reply_model": "r1", "graph_model": "g1"}).json()
        assert not update["synced_to_runtime"]
    with TestClient(create_app()) as c:
        saved = c.get(base).json()
        assert saved["reply_model"] == "r1" and saved["graph_model"] == "g1"
        error(c.post(base + "/start", json={"switch": True}), "AGENT_START_FAILED", 502)
        result = c.patch(base + "/models", json={"reply_model": ""}).json()
        assert not result["synced_to_runtime"] and result["agent"]["status"] == "error"
        assert result["graph_model"] == "g1"
        assert result["reply_model"] == result["agent"]["link_config"]["model"] == ""


@pytest.mark.parametrize(
    "aid,link",
    [("mock", None), ("agy", ACP), ("agy", STREAM), ("codex", CLI), ("opencode", CLI), (MA_ID, None)],
)
def test_t40_t41_t42_models_on_wire_and_in_audit(tmp_path, ma, aid, link):
    models = {"reply_model": "model-flagship", "graph_model": "model-cheap-fast"}
    if link:
        install(tmp_path, aid)
        scenario(
            tmp_path,
            aid,
            initialize={"agentCapabilities": {"sessionCapabilities": {"setModel": True}}},
            unsupported=True,
        )
    if aid == MA_ID:
        link = ma.link
    base = "/api/agents/" + aid
    with TestClient(create_app()) as c:
        r = c.app.state.runtimes["default"]
        if link:
            assert c.post(
                base + "/link", json=link | {"reply_model": "old", "max_turns": 20}
            ).is_success
            assert c.post(base + "/start", json={"switch": True}).is_success
            assert c.put(SIM, json={"agent_id": aid, "reassign": True}).is_success
        before = c.get(base).json()["runtime"]["pid"]
        with c.websocket_connect("/ws/events") as ws:
            assert ws.receive_json()["type"] == "connected"
            update = c.patch(base + "/models", json=models).json()
            assert update["synced_to_runtime"] and update["agent"]["status"] == "running"
            event = ws.receive_json()
            if event["type"] == "agent_state":
                event = ws.receive_json()
            assert event == {
                "type": "agent_models_updated",
                "agent_id": aid,
                "twin_id": "default",
                "synced_to_runtime": True,
                **models,
            }
        after = update["agent"]["runtime"]["pid"]
        if link == STREAM:
            assert before != after and after
            gone(before)
        else:
            assert before == after

        async def simulate():
            await r.scheduler.inbound(r.simulator.make(text="独立测试"), 0.01)
            await settle(r)

        c.portal.call(simulate)
        sent = c.get("/api/audit").json()["outbound"][0]
        actual_reply = ma.agent_mode if aid == MA_ID else models["reply_model"]
        assert sent["delivery_status"] == "SENT" and sent["model_used"] == actual_reply
        recall = c.post(
            "/api/knowledge/recall", json={"query": "Q3", "zone": "owner_self", "limit": 5}
        ).json()
        graph = c.post("/api/context/curate", json={"source_text": "Q3 试点里程碑"}).json()
        assert recall["answer"] and graph["summary"]
        assert set(graph["proposals"]) == {"entities", "relationships", "insights"}
        active = c.get("/api/health").json()["active_agent"]
        assert (
            active["reply_model"] == models["reply_model"]
            and active["graph_model"] == models["graph_model"]
        )
        assert (
            c.get("/api/agents").json()["active_agent"]["last_models_used"]
            == active["last_models_used"]
        )
        protocol = link["protocol"] if link else "mock"
        for role, result in (("reply", None), ("recall", recall), ("graph", graph)):
            diag = active["last_models_used"][role]
            slot = "graph_model" if role == "graph" else "reply_model"
            assert diag["agent_id"] == aid and diag["protocol"] == protocol
            assert diag["model_slot"] == slot and diag["model_role"] == role
            assert diag["configured_model"] == models[slot]
            actual = ma.agent_mode if aid == MA_ID else models[slot]
            assert diag["model"] == diag["model_used"] == actual
            assert diag["trace_id"] and diag["latency_ms"] >= 0 and diag["at_ms"]
            assert "Q3" not in str(diag)
            if result:
                assert result["diagnostics"] == diag
                for key in ("protocol", "agent_id", "model", "model_role", "model_slot", "model_used"):
                    assert result[key] == diag[key]

        expected = [models["reply_model"], models["reply_model"], models["graph_model"]]
        if aid == MA_ID:
            created = ma.matching("/sessions")
            assert len(created) == 3
            assert all({"model", "model_mode", "mode"}.isdisjoint(call["body"]) for call in created)
        elif protocol == "mock":
            recorded = r.hosting._handles[aid].transport.invocations
            assert [call["model"] for call in recorded] == expected
            assert [call["model_role"] for call in recorded] == ["reply", "recall", "graph"]
        elif protocol == "acp":
            frames = calls(tmp_path, aid)
            assert [
                call["params"]["model"] for call in frames if call.get("method") == "session/prompt"
            ] == expected
            assert [
                call["params"]["modelId"]
                for call in frames
                if call.get("method") == "session/set_model"
            ] == expected
        else:
            invocations = [call for call in calls(tmp_path, aid) if "argv" in call]
            flag = "-m" if aid == "codex" else "--model"
            assert [call["argv"][call["argv"].index(flag) + 1] for call in invocations] == expected
            assert [call["stream"] for call in invocations] == [link == STREAM, link == STREAM, False]
            gone(invocations[-1]["pid"])
            if link == STREAM:
                assert active["pid"] == invocations[1]["pid"] != invocations[2]["pid"]

        changed = c.patch(base + "/models", json={"graph_model": ""}).json()
        assert changed["synced_to_runtime"] and changed["agent"]["runtime"]["pid"] == active["pid"]
        default = c.post("/api/context/curate", json={"source_text": "默认槽位"}).json()
        assert default["diagnostics"]["configured_model"] == ""
        assert default["model_used"] != models["reply_model"]
        if protocol == "cli":
            last = [call for call in calls(tmp_path, aid) if "argv" in call][-1]
            assert not {"-m", "--model"}.intersection(last["argv"])
            assert c.get(base).json()["runtime"]["pid"] == active["pid"]
            gone(last["pid"])
        if protocol == "acp":
            assert "model" not in calls(tmp_path, aid)[-1]["params"]
        if aid == MA_ID:
            assert default["model_used"] == ma.agent_mode
            assert len(ma.matching("/sessions")) == 3 and len(ma.matching("/prompt")) == 1
        assert c.post(base + "/stop").is_success
        if active["pid"]:
            gone(active["pid"])
        for path, payload, role in (
            ("context/curate", {"source_text": "graph"}, "graph"),
            ("knowledge/recall", {"query": "recall"}, "recall"),
        ):
            failure = error(c.post("/api/" + path, json=payload), "NO_RUNNING_AGENT")
            assert failure["model_role"] == role and failure["twin_id"] == "default"


@pytest.mark.parametrize("aid", ["agy", MA_ID])
async def test_t42_same_session_different_models(runtime, tmp_path, ma, aid):
    r = runtime
    models = {"reply_model": "r1", "graph_model": "g1"}
    if aid == MA_ID:
        await start_ma(r, ma, **models)
    else:
        config = {"id": "engine", "category": "model", "options": [{"value": "r1"}, {"value": "g1"}]}
        install(tmp_path)
        scenario(tmp_path, new={"configOptions": [config]})
        await r.hosting.link(aid, AgentLinkInput(**ACP, **models))
        await r.hosting.start(aid, switch=True)
    request = req("same")
    await r.hosting.generate(aid, request)
    await r.hosting.generate(aid, request.model_copy(update={"role": "knowledge_qa"}))
    result = await r.hosting.generate(aid, request.model_copy(update={"role": "graph_curation"}))
    assert result.diagnostics["configured_model"] == "g1" and result.model_role == "graph"
    if aid == MA_ID:
        assert result.model_used == ma.agent_mode and result.reply_text == "第3轮"
        assert len(ma.matching("/sessions")) == 1 and len(ma.matching("/prompt")) == 2
    else:
        assert result.model_used == "g1"
        assert [
            x["params"]["value"]
            for x in calls(tmp_path)
            if x.get("method") == "session/set_config_option"
        ] == ["r1", "g1"]


def test_t41_t42_recall_scope_graph_suggestions_and_read_only(client, tmp_path):
    r = client.app.state.runtimes["default"]
    doc = tmp_path / "reference.md"
    doc.write_text("知识召回里程碑材料")
    client.post("/api/knowledge/sources", json={"path": str(doc)})
    api = "/api/knowledge/recall"
    external = client.post(api, json={"query": "里程碑", "zone": "external"}).json()
    assert external["items"] == external["citations"] == []
    owner = client.post(api, json={"query": "里程碑", "limit": 1}).json()
    assert owner["citations"] == [owner["items"][0]["chunk_id"]]
    assert "里程碑" in owner["answer"]
    vault = r.ws.vault_path
    before = {p: p.read_bytes() for p in vault.rglob("*.md")}
    graph_api = "/api/context/curate"
    data = client.post(graph_api, json={"source_text": "星桥 Bearer synthetic-private-value"}).json()
    assert "synthetic-private-value" not in str(data) and "已脱敏" in data["summary"]
    assert client.post(graph_api, json={"source_text": "x" * 12001}).status_code == 422
    assert before == {p: p.read_bytes() for p in vault.rglob("*.md")}


async def test_t38_expiry_and_failed_refresh_replace_snapshot(runtime, tmp_path):
    install(tmp_path, help_text="models")
    scenario(tmp_path, output="only\tAvailable")
    host = runtime.hosting
    await host.link("agy", AgentLinkInput(**CLI))
    key, saved_at, catalog = host._model_catalog_cache["agy"]
    host._model_catalog_cache["agy"] = (key, saved_at - 300_001, catalog)
    scenario(tmp_path, output="ignore\tfailed", exit=1)
    refreshed = await host.get_models("agy")
    assert not refreshed["cached"]
    empty_catalog(refreshed, "error")
    empty_catalog(host.store.configs()["agy"]["model_catalog"], "error")
    assert host.item("agy")["model_catalog"]["available_models_count"] == 0


async def test_t40_t42_rotating_worker_does_not_interrupt_graph_child(runtime, tmp_path):
    install(tmp_path, help_text="--input-format stream-json", mode="slow")
    host = runtime.hosting
    await host.link("agy", AgentLinkInput(**STREAM, reply_model="first", graph_model="second"))
    await host.start("agy", switch=True)
    worker = host.active_agent()["pid"]
    transport = host._handles["agy"].transport
    task = asyncio.create_task(runtime.curate_graph("本周试点"))
    await wait_until(lambda: transport.active_subprocesses)
    child = next(iter(transport.active_subprocesses))
    await host.update_models("agy", reply_model="new")
    current = host.active_agent()["pid"]
    assert current != worker and child.returncode is None and not task.done()
    gone(worker)
    await host.stop("agy")
    with pytest.raises(HostingError) as failure:
        await task
    assert failure.value.status_code == 502 and failure.value.code == "AGENT_GENERATION_FAILED"
    gone(child.pid)
    gone(current)
    assert not transport.active_subprocesses


async def test_t40_rotate_failure_does_not_leave_running_handle(runtime, tmp_path):
    binary = install(tmp_path, help_text="--input-format stream-json")
    host = runtime.hosting
    await host.link("agy", AgentLinkInput(**STREAM))
    await host.start("agy", switch=True)
    worker = host.active_agent()["pid"]
    os.unlink(binary)
    with pytest.raises(HostingError) as failure:
        await host.update_models("agy", reply_model="unavailable")
    assert failure.value.code == "AGENT_START_FAILED"
    assert host.item("agy")["status"] == "error" and host.active_agent() is None
    gone(worker)


def test_t40_legacy_update_and_workspace_isolation(client):
    base = "/api/agents/mock/models"
    assert client.post(
        "/api/workspaces", json={"workspace_id": "other", "display_name": "隔离"}
    ).is_success
    client.patch(base, json={"graph_model": "cost-saving"})
    result = client.put(
        "/api/agents", json={"primary": "mock", "profiles": {"mock": {"model": "classic"}}}
    )
    assert result.json()["active_agent"]["reply_model"] == "classic"
    assert client.get(base).json()["graph_model"] == "cost-saving"
    assert client.get("/api/agents/mock").json()["link_config"]["model"] == "classic"
    assert client.post("/api/knowledge/recall", json={"query": "test"}).json()["model"] == "classic"
    other = client.get("/api/health?workspace=other").json()["active_agent"]
    assert other["reply_model"] == other["graph_model"] == "" and not other["last_models_used"]


def test_t42_nonempty_graph_proposals_are_redacted(tmp_path):
    binary = tmp_path / "agy"
    binary.write_text(
        f"#!{sys.executable}\n"
        + r"""
import json,sys
if sys.argv[1]=="--version": print("1.0")
elif sys.argv[1]=="--help": print("models")
elif sys.argv[1]=="models": print("organizer\tOrganizer")
else:
    assert sys.argv[sys.argv.index("--model")+1] == "organizer"
    prompt = sys.stdin.read()
    assert "hidden-value" not in prompt and "已脱敏" in prompt
    assert '"layer": "graph"' in prompt
    print(json.dumps({"action":"reply", "reply_text":"核对试点",
        "model_used":"untrusted", "diagnostics":{"model":"forged"},
        "proposals":{"entities":[{"name":"星桥"}],"relationships":[{"predicate":"负责"}],
        "insights":["Bearer hidden-output"]}}))
"""
    )
    binary.chmod(0o700)
    with TestClient(create_app()) as c:
        assert c.post("/api/agents/agy/link", json=CLI | {"graph_model": "organizer"}).is_success
        assert c.post("/api/agents/agy/start", json={"switch": True}).is_success
        response = c.post("/api/context/curate", json={"source_text": "星桥 Bearer hidden-value"})
        assert response.is_success
        result = response.json()
        assert result["summary"] == "核对试点"
        assert result["model_used"] == result["diagnostics"]["model"] == "organizer"
        assert result["proposals"]["entities"] == [{"name": "星桥"}]
        assert result["proposals"]["insights"] == ["[已脱敏]"]


def test_t33_link_reuses_verified_acp_handshake(client, tmp_path):
    install(tmp_path)
    scenario(tmp_path, new={"availableModels": [{"modelId": "live-test"}]})
    response = client.post("/api/agents/agy/link", json=ACP)
    assert catalog_ids(response.json()["model_catalog"], "acp_protocol") == ["live-test"]
    assert client.get("/api/agents/agy/models").json()["cached"]
    frames = calls(tmp_path)
    assert [call["method"] for call in frames] == ["initialize", "session/new"]
    assert frames[0]["pid"] == frames[1]["pid"]
    gone(frames[0]["pid"])
