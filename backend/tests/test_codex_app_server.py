import asyncio
import hashlib
import json
import os
import sqlite3
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from twinforge.agents import AgentRequest, CapabilityProbe, CodexAppServerBackend
from twinforge.agents.codex_app_server import probe_codex_app_server
from twinforge.agents.probe import discover_candidates
from twinforge.api import create_app
from twinforge.config import AgentLinkInput, AgentSettings
from twinforge.connectors.images import PreparedImage, write_private
from twinforge.storage.hosting import SCHEMA_V3, HostingStore

STUB = r"""
import sys,os,json,time
from pathlib import Path
args=sys.argv[1:]
if args==["--version"]:
    print("codex-cli 0.179.0")
    if mode=="broken": print("Missing optional dependency")
    if mode=="exit": sys.exit(1)
elif args==["login","status"]:
    if mode=="logout":
        print("Not logged in")
        sys.exit(1)
    print("unknown" if mode=="unknown" else "Logged in using ChatGPT",file=sys.stderr)
elif "--help" in args:
    if mode=="cli_only" and "app-server" in args: sys.exit(1)
    print("--listen" if "app-server" in args else "Commands:\n  app-server\n  exec --json")
elif args[:1]==["exec"]:
    print(json.dumps({"action":"reply","reply_text":"exec"}))
elif args[:3]==["app-server","--listen","stdio://"]:
    tmp=Path(os.environ["TMPDIR"])
    assert tmp.stat().st_mode & 0o777 == 0o700
    private = tmp / "probe"
    private.touch()
    assert private.stat().st_mode & 0o777 == 0o600
    assert all(arg in args for arg in ['approval_policy="never"','sandbox_mode="read-only"',
        'web_search="disabled"','history.persistence="none"','shell_tool','skip_host_skill_discovery'])
    assert not set(os.environ).intersection({"TEST_PRIVATE","GEMINI_API_KEY","HTTPS_PROXY"})
    if (Path(os.environ["CODEX_HOME"])/"config.toml").exists():
        assert "mcp_servers.demo.enabled=false" in args and "private-value" not in str(args)
    log=Path(__file__).with_suffix(".log")
    def record(**values):
        with log.open("a") as f: print(json.dumps(values),file=f)
    record(tmp=str(tmp),pid=os.getpid())
    def emit(**obj): print(json.dumps(obj),flush=True)
    for line in sys.stdin:
        frame=json.loads(line)
        method=frame.get("method")
        params=frame.get("params",{})
        record(method=method)
        if method=="initialize":
            assert params["capabilities"]["experimentalApi"]
            assert params["clientInfo"]["version"]=="1.7.0"
            if mode=="init_hang": time.sleep(30)
            emit(id=1,result={"userAgent":"Codex/0.179.0 private-value"})
        elif method=="initialized": continue
        elif method=="thread/start":
            assert params["ephemeral"] and params["isolatedDynamicTools"]
            assert params["sandbox"]=="read-only" and params["approvalPolicy"]=="never"
            assert params["dynamicTools"]==[] and params["environments"]==[]
            emit(id=2,result={"thread":{"id":"t"},"sandbox":{"type":"readOnly","networkAccess":mode=="network"},
                                "model":"wrong" if mode=="model" else params.get("model","default"),
                                "approvalPolicy":"ask" if mode=="approval" else "never"})
        elif method=="turn/start":
            assert params["threadId"]=="t" and params.get("effort")=="xhigh"
            assert params["model"] in ("demo","graph")
            if mode=="hang": time.sleep(30)
            if len(params["input"])>1:
                image=params["input"][1]
                path=Path(image["path"])
                assert path.parent==tmp and path.stat().st_mode&0o777==0o600 and image["type"]=="localImage"
                assert "view_image" not in args
                if mode=="degrade":
                    emit(id=frame["id"],error={"code":-32602})
                    continue
            elif mode=="degrade": assert "未能成功读取" in params["input"][0]["text"]
            else: assert "view_image" in args
            if mode=="error":
                emit(id=frame["id"],error={"message":"private-value"})
                continue
            emit(id=frame["id"],result={"turn":{"id":"a"}})
            if mode=="reroute": emit(method="model/rerouted")
            emit(method="item/tool/call",id=99,params={})
        elif frame["id"]==99:
            assert "error" in frame
            for phase,text in [("final_answer","连接正常。"),("commentary","other")]:
                emit(method="item/completed",params={"item":{"phase":phase,"type":"agentMessage",
                    "text":json.dumps({"action":"reply","reply_text":text})}})
            emit(method="turn/completed",params={"turn":{"status":"completed"}})
"""


def stub(path, mode=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!{sys.executable}\nmode={mode!r}\n" + STUB)
    path.chmod(0o700)
    return path


def log(path):
    return [json.loads(line) for line in path.with_suffix(".log").read_text().splitlines()]


def cleaned(path):
    for meta in log(path):
        if "pid" in meta:
            assert not Path(meta["tmp"]).exists()
            with pytest.raises(ProcessLookupError):
                os.kill(meta["pid"], 0)


async def test_openbot_versions_and_precedence(tmp_path, monkeypatch):
    base = tmp_path / "runtimes"
    monkeypatch.setenv("TWINFORGE_OPENBOT_RUNTIMES_DIR", str(base))
    app = stub(tmp_path / "app")
    monkeypatch.setenv("TWINFORGE_CHATGPT_CODEX_PATH", str(app))
    for version in ("0.177.3", "0.179.0", "0.180.0-beta.1"):
        stub(base / "linux-x64" / version / "bin/codex")
    folder = base / "linux-x64/1.0.0"
    folder.mkdir()
    (folder / "codex-package.json").write_text(json.dumps({"entrypoint": str(app)}))
    stub(tmp_path / ".bun/bin/codex")
    stub(tmp_path / "codex", "broken")
    manual = stub(tmp_path / "manual")
    choices, checked = discover_candidates("codex", "codex", str(manual))
    assert [c.probe_source for c in choices] == [
        "configured",
        "path",
        *(["openbot_runtime"] * 3),
        "chatgpt_app",
        "common_dir",
    ]
    probe = CapabilityProbe(tmp_path / "probe")
    cap = await probe.probe("codex", "codex")
    assert cap.probe_source == "openbot_runtime" and "0.179.0" in cap.path
    assert cap.supported_protocols == ["app_server", "cli"] and cap.auth_status == "available"
    assert (
        cap.recommended_protocol == cap.protocol == "app_server"
        and cap.checked_locations == checked[1:]
    )
    assert (await probe.probe("codex", "codex", str(manual))).probe_source == "configured"


@pytest.mark.parametrize(
    ("mode", "auth"),
    [("broken", "broken"), ("exit", "broken"), ("unknown", "unknown"), ("logout", "unauthenticated")],
)
async def test_probe_state(tmp_path, mode, auth):
    stub(tmp_path / "codex", mode)
    cap = await CapabilityProbe(tmp_path / "run").probe("codex", "codex")
    assert cap.auth_status == auth and cap.installed == (auth != "broken")
    assert cap.available == cap.installed


def request(**options):
    return AgentRequest(trace_id="trial", workspace_id="default", user_payload="离线测试", **options)


def backend(path, timeout=4):
    return CodexAppServerBackend(
        str(path), AgentSettings(model="demo", effort="xhigh", timeout_sec=timeout), path.parent
    )


@pytest.mark.parametrize(
    "mode", ["", "degrade", "image", "error", "reroute", "network", "approval", "model"]
)
async def test_rpc(tmp_path, monkeypatch, mode):
    path = stub(tmp_path / "codex", mode)
    root = tmp_path / ".codex"
    root.mkdir()
    (root / "config.toml").write_text('[mcp_servers.demo]\ncommand="private-value"')
    for key in ("TEST_PRIVATE", "GEMINI_API_KEY", "HTTPS_PROXY"):
        monkeypatch.setenv(key, "private-value")
    agent = backend(path)
    if mode in ("image", "degrade"):
        image = PreparedImage(
            index=1,
            attachment_id="a",
            message_id="m",
            mime_type="image/png",
            size_bytes=3,
            width=1,
            height=1,
            sha256=hashlib.sha256(b"abc").hexdigest(),
            local_path=write_private(tmp_path, b"abc"),
        )
        response = await agent.generate(request(images=[image]))
        assert response.diagnostics["image_delivery"] == (
            "degraded" if mode == "degrade" else "acp_inline"
        )
        assert sum(x.get("method") == "turn/start" for x in log(path)) == 1 + (mode == "degrade")
    elif mode:
        with pytest.raises(RuntimeError) as info:
            await agent.generate(request())
        assert "private-value" not in str(info.value)
    else:
        response = await agent.generate(request())
        assert response.model_used == "demo" and response.reply_text == "连接正常。"
        assert [x["method"] for x in log(path)[1:5]] == [
            "initialize",
            "initialized",
            "thread/start",
            "turn/start",
        ]
    cleaned(path)


@pytest.mark.parametrize("mode", ["timeout", "cancel", "init_hang"])
async def test_reaped(tmp_path, mode):
    path = stub(tmp_path / "codex", "init_hang" if mode == "init_hang" else "hang")
    if mode == "cancel":
        task = asyncio.create_task(backend(path).generate(request()))
        async with asyncio.timeout(3):
            while not path.with_suffix(".log").exists() or len(log(path)) < 5:
                await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        with pytest.raises(TimeoutError):
            if mode == "timeout":
                await backend(path, 0.6).generate(request())
            else:
                await probe_codex_app_server(str(path), tmp_path, timeout=0.6)
    cleaned(path)


def test_upgrade_v3_twice(tmp_path):
    with sqlite3.connect(tmp_path / "runtime.db") as db:
        db.executescript(SCHEMA_V3)
        db.execute("PRAGMA user_version=3")
        db.execute("""INSERT INTO agent_configs(agent_id,status,protocol,graph_model,linked_at,updated_at_ms)
                      VALUES ('agy','linked_stopped','acp','demo',1,1)""")
    db.close()
    for _ in range(2):
        store = HostingStore(tmp_path, "default")
        assert store.configs()["agy"]["graph_model"] == "demo"
        assert store.rows("PRAGMA user_version") == [{"user_version": 4}]
        assert not store.rows("PRAGMA foreign_key_check")


@pytest.mark.parametrize("use_uvloop", [False, True])
def test_smoke_and_hot_model(tmp_path, use_uvloop):
    if use_uvloop:
        pytest.importorskip("uvloop")
    path = stub(tmp_path / "codex")
    base = "/api/agents/codex"
    config = {"protocol": "app_server", "reasoning_effort": "xhigh", "reply_model": "demo"}
    with TestClient(create_app(), backend_options={"use_uvloop": use_uvloop}) as client:
        assert client.post("/api/agents/other/test").status_code == 404
        assert client.post(base + "/test").status_code == 409
        assert (
            client.post(base + "/verify", json={**config, "cli_mode": "oneshot_exec"}).status_code
            == 422
        )
        assert (
            client.post(
                base + "/verify", json={**config, "command_args": ["--enable", "hooks"]}
            ).status_code
            == 422
        )
        handshake = client.post(base + "/verify", json=config).json()["handshake"]
        assert handshake["initialized"] and handshake["server_version"] == "0.179.0"
        assert "private-value" not in str(handshake)
        result = client.put(base + "/link", json=config).raise_for_status().json()
        assert result["agent"]["auth_status"] == "available"
        assert all(x.get("method") != "turn/start" for x in log(path))
        for active, model in (("mock", "demo"), ("codex", "graph")):
            if active == "codex":
                client.post(base + "/start", json={"switch": True}).raise_for_status()
                client.patch(base + "/models", json={"reply_model": "graph"}).raise_for_status()
            result = client.post(base + "/test").raise_for_status().json()
            assert result["ok"] and result["model_used"] == model and result["latency_ms"] > 0
            assert client.get("/api/health").json()["active_agent"]["id"] == active
            assert client.get("/api/audit").json()["outbound"] == []
        client.post(base + "/stop").raise_for_status()
        client.put(
            base + "/link", json={"protocol": "cli", "cli_mode": "oneshot_exec"}
        ).raise_for_status()
        assert client.post(base + "/test").json()["reply_preview"] == "exec"
    cleaned(path)


async def test_path_then_chatgpt_then_common_dir(tmp_path, monkeypatch):
    stub(tmp_path / "codex", "exit")
    second = stub(tmp_path / "next/codex")
    monkeypatch.setenv("PATH", os.pathsep.join(map(str, [tmp_path, second.parent])))
    app = stub(tmp_path / "app/codex")
    monkeypatch.setenv("TWINFORGE_CHATGPT_CODEX_PATH", str(app))
    common = stub(tmp_path / ".local/bin/codex")
    probe = CapabilityProbe(tmp_path / "run")
    for path, source in [(second, "path"), (app, "chatgpt_app"), (common, "common_dir")]:
        cap = await probe.probe("codex", "codex")
        assert cap.path == str(path) and cap.probe_source == source
        path.unlink()


async def test_dynamic_runtime_drives_simulator_reply(runtime, tmp_path):
    root = tmp_path / ".local/share/OpenBot/provider-runtimes/codex/linux-x64"
    stub(tmp_path / "codex", "broken")
    first = stub(root / "0.178.0/bin/codex")
    hosting = runtime.hosting
    linked = await hosting.link(
        "codex",
        AgentLinkInput(
            protocol="app_server",
            reply_model="demo",
            reasoning_effort="xhigh",
        ),
    )
    assert linked["agent"]["path"] == str(first)
    latest = stub(root / "0.179.0/bin/codex")
    await hosting.refresh()
    await hosting.start("codex", switch=True)
    hosting.bind_connector("simulator", "codex", reassign=True)
    assert hosting.active_agent()["path"] == str(latest)
    event = runtime.simulator.make(text="离线验证")
    await runtime.scheduler.inbound(event, window=0.05)
    async with asyncio.timeout(5):
        await asyncio.gather(*runtime.scheduler.tasks)
    detail = runtime.audit.trace(event.trace_id)
    assert detail["summary"]["can_rate"]
    (row,) = detail["outbound"]
    assert row["delivery_status"] == "SENT" and row["model_used"] == "demo"
    assert hosting.active_agent()["last_models_used"]["reply"]["protocol"] == "app_server"
    assert not any(line.get("method") == "turn/start" for line in log(first))
    cleaned(first)
    cleaned(latest)


@pytest.mark.parametrize("mode", ["logout", "error"])
def test_failed_smoke_is_read_only(tmp_path, mode):
    path = stub(tmp_path / "codex", mode)
    base = "/api/agents/codex"
    with TestClient(create_app()) as client:
        client.put(
            base + "/link",
            json={"protocol": "app_server", "reply_model": "demo", "reasoning_effort": "xhigh"},
        ).raise_for_status()
        before = client.get("/api/agents").json()["items"]
        result = client.post(base + "/test").raise_for_status().json()
        assert not result["ok"] and result["error"] and "private-value" not in str(result)
        assert ("codex login" in result["error"]) == (mode == "logout")
        after = client.get("/api/agents").json()["items"]
        for state in [before, after]:
            assert next(i for i in state if i["id"] == "codex")["status"] == "linked_stopped"
        assert client.get("/api/audit").json()["outbound"] == []
    cleaned(path)


def test_missing_app_server_keeps_exec_available(tmp_path):
    stub(tmp_path / "codex", "cli_only")
    base = "/api/agents/codex"
    with TestClient(create_app()) as client:
        cap = client.get(base).raise_for_status().json()
        assert cap["recommended_protocol"] == "cli" and cap["app_server_command"] == []
        assert client.post(base + "/verify", json={"protocol": "app_server"}).status_code == 400
        client.put(
            base + "/link", json={"protocol": "cli", "cli_mode": "oneshot_exec"}
        ).raise_for_status()
        assert client.post(base + "/test").json()["reply_preview"] == "exec"
