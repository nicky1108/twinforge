"""Synthetic CLIs use real pipes and signals, without contacting the IM services."""

import asyncio
import json
import os
import signal
import sys
import time
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient
from twinforge.agents.acp import sanitize
from twinforge.api import create_app
from twinforge.config import FeishuConfig, Settings
from twinforge.connectors import cli_manager as cli
from twinforge.connectors.base import OutboundMessage
from twinforge.connectors.feishu import FeishuConnector
from twinforge.storage import HostingError

STATUS = "/api/connectors/cli/status"
DING = "/api/connectors/dingtalk/cli/"
FEISHU = "/api/connectors/feishu/cli/"
PROFILES = [
    {"profile": "demo:one", "userName": "甲", "corpName": "示例", "status": "active"},
    {"profile": "demo:two", "user_name": "乙", "corp_name": "团队", "status": "active"},
    {"profile": "demo:old", "status": "expired"},
]
LARK = {
    "loggedIn": True,
    "identities": ["bot", "user"],
    "name": "示例账号",
    "accessToken": "synthetic-private",
}
MESSAGE = {
    "sender_id": "guest",
    "message_id": "msg",
    "chat_id": "room",
    "conversation_id": "room",
    "content": "你好",
    "message_type": "text",
}


def executable(path, source):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!{sys.executable}\n" + source)
    path.chmod(0o700)
    return path


def fake(home, name="dws", *, auth=None, mode="listen"):
    auth = (
        auth if auth is not None else ([{**PROFILES[0], "isCurrent": True}] if name == "dws" else LARK)
    )
    output = auth if isinstance(auth, str) else json.dumps(auth)
    return executable(
        home / name,
        f"""
import json,os,signal,sys,time,select
from pathlib import Path
home = Path.home()
mode={mode!r}
args=sys.argv[1:]
assert not os.environ.get("OPENAI_API_KEY")
assert home==Path(__file__).parent or home in Path(__file__).parents
with open(home/"commands","a") as f:
    print(json.dumps(args),file=f)
if args==["--version"]:
    print("CLI v1.2.3-beta")
elif args[:2] in (["auth","status"],["profile","list"]):
    if mode=="plain" and "--json" in args:
        print("unknown flag: --json",file=sys.stderr)
        sys.exit(1)
    if mode=="unconfigured":
        print({output!r},file=sys.stderr)
        sys.exit(3)
    print({output!r})
elif args==["whoami"]:
    print(json.dumps({{"identity":"user","user_name":"本地用户"}}))
elif "consume" in args:
    def done(*_):
        (home/"term").write_text("SIGTERM")
        sys.exit(0)
    signal.signal(signal.SIGTERM,done)
    if mode=="timeout":time.sleep(30)
    if mode=="auth":
        print("401 unauthorized accessToken=synthetic-private",file=sys.stderr,flush=True)
        sys.exit(1)
    if mode=="fail":sys.exit(2)
    if select.select([sys.stdin],[],[],0)[0]:sys.exit(9)
    print("[event] ready event_key=im",file=sys.stderr,flush=True)
    print("not json",flush=True)
    print(json.dumps({MESSAGE!r}),flush=True)
    if mode in ("exit","expired"):
        time.sleep(.12)
        if mode=="exit":sys.exit(1)
        print("token expired",file=sys.stderr,flush=True)
    time.sleep(30)
elif "+chat-messages-list" in args:
    print(json.dumps({{"data":{{"items":[{MESSAGE!r}]}}}}))
else:
    print(json.dumps({{"code":0}}))
""",
    )


def calls(home):
    return [json.loads(line) for line in (home / "commands").read_text().splitlines()]


async def wait_for(condition):
    async with asyncio.timeout(4):
        while not condition():
            await asyncio.sleep(0.01)


def test_real_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "not-for-cli")
    monkeypatch.setenv("MA_WORKSPACE_TOKEN", "not-for-cli")
    monkeypatch.setenv("DWS_CONFIG_DIR", "dedicated")
    assert cli.real_user_home() == tmp_path
    assert not set(cli.SYSTEM_CLI_BIN_DIRS).intersection(cli.candidate_bin_dirs(tmp_path))
    for version in ("v9.0", "v20.1"):
        (tmp_path / ".nvm/versions/node" / version / "bin").mkdir(parents=True)
    path = executable(tmp_path / ".local/bin/tool", "")
    shim = tmp_path / "dws"
    shim.symlink_to(path)
    assert cli.resolve_cli_binary("dws") == str(shim)
    assert cli.resolve_cli_binary("dws", search_dirs=[]) is None
    assert cli.candidate_bin_dirs(tmp_path, [shim, shim, path]) == [shim, path]
    for value in ("", "/usr/bin:/bin"):
        monkeypatch.setenv("PATH", value)
        dirs = cli.candidate_bin_dirs(tmp_path)
        assert set(cli.SYSTEM_CLI_BIN_DIRS).issubset(dirs)
        assert all(
            tmp_path / d in dirs
            for d in (".local/bin", ".npm-global/bin", ".nvm/versions/node/v20.1/bin")
        )
    monkeypatch.setenv("TWINFORGE_CLI_DISABLE_SYSTEM_DIRS", "1")
    env = cli.cli_subprocess_env(tmp_path, extra_path_dirs=[tmp_path])
    assert env["HOME"] == str(tmp_path) and env["DWS_CONFIG_DIR"] == "dedicated"
    assert env["PATH"].split(os.pathsep)[0] == str(tmp_path)
    assert "not-for-cli" not in str(env)
    assert not set(cli.SYSTEM_CLI_BIN_DIRS).intersection(cli.candidate_bin_dirs(tmp_path))


def test_cli_preserves_session_environment(tmp_path, monkeypatch):
    session = {
        "TMPDIR": "/var/folders/ab/example/T/",
        "TEMP": "/tmp/temporary",
        "TMP": "/tmp/scratch",
        "XDG_RUNTIME_DIR": "/run/user/501",
        "USER": "demo-user",
        "LOGNAME": "demo-login",
    }
    for key, value in session.items():
        monkeypatch.setenv(key, value)

    env = cli.cli_subprocess_env(tmp_path)
    assert {key: env[key] for key in session} == session
    assert session.keys().isdisjoint(cli._cli_filters(env))
    line = " ".join(session.values())
    assert sanitize(line, session) == line


async def test_cli_environment_redacts_only_sensitive_values(runtime, tmp_path, monkeypatch):
    ordinary = {
        "TZ": "UTC",
        "NO_PROXY": "1.2",
        "no_proxy": "local",
        "DWS_CONFIG_DIR": "dws",
        "LARK_CLI_CONFIG_DIR": "lark",
    }
    for key, value in ordinary.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("SSL_CERT_FILE", "beta")
    monkeypatch.setenv("https_proxy", "synthetic-proxy")
    monkeypatch.setenv("EXAMPLE_API_KEY", "synthetic-private")
    line = "dws lark local 1.2.3-beta 12:00 UTC"
    assert sanitize(line, ordinary) == line
    fake(
        tmp_path,
        auth=[
            {
                **PROFILES[0],
                "expiresAt": line,
                "userName": "synthetic-proxy",
                "corpName": "synthetic-private",
            }
        ],
    )
    s = await runtime.cli_manager.probe("dingtalk")
    assert s.version == "1.2.3-beta" and s.profiles[0].expires_at == line
    assert s.profiles[0].user_name == s.profiles[0].corp_name == "[已脱敏]"


def test_projection_and_ws(client, tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "never-pass")
    profiles = [
        {
            **PROFILES[0],
            "accessToken": "synthetic-private",
            "refreshToken": "synthetic-private",
            "isOrgCurrent": True,
            "isPrimary": True,
            "cookie": "synthetic-private",
        },
        PROFILES[1],
        {"profile": "bad name", "status": "active"},
    ]
    binary = fake(tmp_path, auth={"data": {"profiles": profiles}})
    fake(tmp_path, "lark-cli")
    with client.websocket_connect("/ws/events") as ws:
        assert ws.receive_json()["type"] == "connected"
        response = client.get(STATUS + "?refresh=true")
        for _ in range(2):
            msg = ws.receive_json()
            assert msg["type"] == "cli_connector_status" and "synthetic-private" not in str(msg)
    d, l = response.json()["items"]
    assert d["binary_path"] == str(binary) and d["version"] == "1.2.3-beta"
    assert len(d["profiles"]) == 2 and d["profiles"][0]["is_primary"]
    assert d["selected_profile"] == d["current_profile"] == "demo:one"
    assert d["account_name"] == "甲 · 示例" and l["account_name"] == "示例账号"
    assert l["auth_identities"] == ["bot", "user"]
    for text in (response.text, client.get("/api/connectors").text):
        assert "synthetic-private" not in text and "refreshToken" not in text
    assert client.get(STATUS + "?workspace=unknown").status_code == 404
    assert client.post(DING + "connect", json={"token": "forbidden"}).status_code == 422
    assert client.post(FEISHU + "install", json={"argv": "anything"}).status_code == 422


@pytest.mark.parametrize(
    "auth,status",
    [
        ({"authenticated": True, "identity": "bot", "app_name": "示例"}, "authenticated"),
        ({"status": "valid", "expires_at": 1}, "expired"),
        ("logged in as user", "authenticated"),
        ("No active config", "needs_auth"),
        ("not logged in", "needs_auth"),
        ("token expired", "expired"),
        ({"logged_in": False}, "needs_auth"),
    ],
)
async def test_lark_versions(runtime, tmp_path, auth, status):
    fake(tmp_path, "lark-cli", auth=auth, mode="plain")
    s = await runtime.cli_manager.probe("feishu")
    assert s.auth_status == status
    assert ["auth", "status"] in calls(tmp_path)
    if status == "expired":
        assert "config init" not in s.auth_command
    if status == "needs_auth":
        with pytest.raises(HostingError, match="授权") as caught:
            await runtime.cli_manager.connect("feishu")
        assert caught.value.code == "CLI_NEEDS_AUTH"


async def test_lark_unconfigured_stderr(runtime, tmp_path):
    error = {
        "type": "config",
        "subtype": "not_configured",
        "message": "not configured",
        "secret": "synthetic-private",
    }
    fake(tmp_path, "lark-cli", auth={"ok": False, "error": error}, mode="unconfigured")
    s = await runtime.cli_manager.probe("feishu")
    assert s.auth_status == "needs_auth" and not s.last_error
    assert "config init" in s.auth_command and "auth login" in s.auth_command
    assert "synthetic-private" not in s.model_dump_json()
    assert calls(tmp_path) == [["--version"], ["auth", "status", "--json"]]


@pytest.mark.parametrize(
    "error,expected",
    [
        ({"type": "config"}, "needs_auth"),
        ({"subtype": "not_configured"}, "needs_auth"),
        ({"message": "not configured"}, "needs_auth"),
        ({"type": "network"}, "error"),
    ],
)
def test_lark_json_error(error, expected):
    s = cli.CLIConnectorStatus(platform="feishu", binary="lark-cli")
    cli._lark_auth(s, 0, json.dumps({"ok": False, "error": error}), "", {})
    assert s.auth_status == expected


async def test_lark_ready_bot_with_expired_user(runtime, tmp_path):
    auth = {
        "brand": "feishu",
        "identity": "bot",
        "identities": {
            "bot": {"status": "ready", "available": True, "tenantAccessToken": "synthetic-private"},
            "user": {
                "status": "missing",
                "available": False,
                "tokenStatus": "expired",
                "userName": "示例用户",
                "refreshToken": "synthetic-private",
            },
        },
    }
    fake(tmp_path, "lark-cli", auth=auth)
    s = await runtime.cli_manager.connect("feishu")
    assert s.auth_status == "authenticated" and s.auth_identities == ["bot"]
    assert s.account_name == "feishu"
    assert "synthetic-private" not in s.model_dump_json()
    assert ["event", "consume", "im.message.receive_v1", "--as", "bot"] in calls(tmp_path)


async def test_lark_whoami_cannot_add_unavailable_identity(runtime, tmp_path):
    auth = {"identities": {"bot": {"status": "ready"}, "user": {"available": False}}}
    fake(tmp_path, "lark-cli", auth=auth)
    s = await runtime.cli_manager.probe("feishu")
    assert ["whoami"] in calls(tmp_path)
    assert s.auth_status == "authenticated" and s.auth_identities == ["bot"]
    assert not s.account_name


@pytest.mark.parametrize("key", ["userName", "brand", "appId"])
def test_lark_account_projection_masks_nested_credentials(key):
    auth = {
        key: "synthetic-private",
        "identities": {"bot": {"available": True, "tenantAccessToken": "synthetic-private"}},
    }
    s = cli.CLIConnectorStatus(platform="feishu", binary="lark-cli")
    cli._lark_auth(s, 0, json.dumps(auth), "", {})
    assert s.account_name == "[已脱敏]" and "synthetic-private" not in s.model_dump_json()


@pytest.mark.parametrize(
    "user,status,identities",
    [
        ({"available": True}, "authenticated", ["user"]),
        ({"status": "active"}, "authenticated", ["user"]),
        ({"status": "valid"}, "authenticated", ["user"]),
        ({"status": "authenticated"}, "authenticated", ["user"]),
        ({"status": "missing", "tokenStatus": "expired"}, "expired", []),
        ({"available": "true", "status": "missing"}, "needs_auth", []),
    ],
)
def test_lark_structured_identities(user, status, identities):
    auth = {
        "identity": "bot",
        "identities": {
            "bot": {"available": False},
            "user": {**user, "userName": "示例用户", "accessToken": "synthetic-private"},
            "other": {"available": True},
        },
    }
    s = cli.CLIConnectorStatus(platform="feishu", binary="lark-cli")
    cli._lark_auth(s, 0, json.dumps({"data": auth}), "", {})
    assert s.auth_status == status and s.auth_identities == identities
    if identities:
        assert s.account_name == "示例用户"
    assert "synthetic-private" not in s.model_dump_json()


async def test_dws_refreshable_global_current_connects(runtime, tmp_path):
    profiles = [
        {**PROFILES[0], "isOrgCurrent": True, "isCurrent": False},
        {
            **PROFILES[1],
            "isOrgCurrent": True,
            "isCurrent": True,
            "status": "expired",
            "refreshExpAt": cli.now_ms() + 86_400_000,
            "refreshToken": "synthetic-private",
        },
    ]
    fake(tmp_path, auth={"currentProfile": "demo:two", "profiles": profiles})
    s = await runtime.cli_manager.connect("dingtalk")
    assert s.auth_status == "authenticated" and s.profiles[1].status == "active"
    assert s.selected_profile == s.current_profile == "demo:two"
    assert [p.is_current for p in s.profiles] == [False, True]
    assert s.profiles[1].refresh_exp_at == str(profiles[1]["refreshExpAt"])
    assert "synthetic-private" not in s.model_dump_json()
    assert calls(tmp_path)[-1][:2] == ["--profile", "demo:two"]


@pytest.mark.parametrize(
    "expiry,active",
    [
        ("2024-01-01T00:00:01Z", True),
        (1704067201, True),
        ("1704067200000", False),
        ("2023-12-31T23:59:59Z", False),
        (None, False),
        ("invalid", False),
    ],
)
def test_dws_refresh_expiry(monkeypatch, expiry, active):
    monkeypatch.setattr(cli, "now_ms", lambda: 1704067200000)
    profile = {**PROFILES[2], "refresh_exp_at": expiry, "is_current": True}
    s = cli.CLIConnectorStatus(platform="dingtalk", binary="dws")
    cli._ding_auth(s, 0, json.dumps([profile]), "", {}, None)
    assert s.profiles[0].status == ("active" if active else "expired")
    assert s.auth_status == ("authenticated" if active else "expired")


@pytest.mark.parametrize(
    "top,flags,expected",
    [
        ({"currentProfile": "demo:two"}, {"isCurrent": True}, "demo:two"),
        ({"currentProfile": "demo:two"}, {}, "demo:two"),
        ({}, {"is_current": True}, "demo:one"),
        ({}, {"isCurrent": False}, None),
        ({}, {}, "demo:two"),
    ],
)
def test_dws_global_flags_take_precedence_over_org(top, flags, expected):
    rows = [{**PROFILES[0], **flags}, {**PROFILES[1], "isOrgCurrent": True}]
    s = cli.CLIConnectorStatus(platform="dingtalk", binary="dws")
    cli._ding_auth(s, 0, json.dumps({**top, "data": {"profiles": rows}}), "", {}, None)
    assert s.current_profile == expected
    assert [p.is_current for p in s.profiles] == [p.profile == expected for p in s.profiles]


def test_explicit_profile_required(client, tmp_path):
    assert client.post(DING + "connect").json()["code"] == "CLI_NOT_INSTALLED"
    fake(tmp_path, auth={"data": PROFILES})
    for body, code in (
        ({}, "PROFILE_REQUIRED"),
        ({"profile": "absent"}, "INVALID_PROFILE"),
        ({"profile": "demo:old"}, "CLI_PROFILE_EXPIRED"),
    ):
        assert client.post(DING + "connect", json=body).json()["code"] == code
    assert not Settings().load().dingtalk.enabled
    result = client.post(DING + "connect", json={"profile": "demo:two"}).json()
    assert result["status"]["connection_status"] == "connected"
    assert result["binding"]["route_block_reason"] == "UNBOUND_CONNECTOR"
    assert Settings().load().dingtalk.cli_profile == "demo:two"
    assert client.post(DING + "disconnect").status_code == 200
    assert not Settings().load().dingtalk.enabled


def test_dingtalk_internal_survives_connector_edits(tmp_path):
    settings = Settings()
    path = settings.directory("default") / "workspace.yaml"
    path.write_text("dingtalk:\n  internal: true\n")
    settings.save(settings.load())
    assert settings.load().dingtalk.internal is True
    base = "/api/connectors/dingtalk"
    with TestClient(create_app()) as client:
        conn = client.app.state.runtimes["default"].connectors.get("dingtalk")

        def check_zones():
            assert settings.load().dingtalk.internal is True
            assert conn.parse({**MESSAGE, "conversationType": "1"}).trust_zone == "internal_dm"
            assert conn.parse({**MESSAGE, "conversationType": "2"}).trust_zone == "internal_group"
            for kind, zone in (("o2o_all", "internal_dm"), ("group_all", "internal_group")):
                event = conn.parse_dws({**MESSAGE, "type": "user_im_message_receive_" + kind})
                assert event.trust_zone == zone

        check_zones()
        client.patch(base + "/reply-policy", json={"silence_seconds": 24}).raise_for_status()
        assert settings.load().dingtalk.reply_policy.silence_seconds == 24
        check_zones()
        client.put(base + "/binding", json={"agent_id": "mock", "reassign": True}).raise_for_status()
        check_zones()
        client.delete(base + "/binding").raise_for_status()
        check_zones()
        fake(tmp_path)
        client.post(DING + "connect", json={"profile": "demo:one"}).raise_for_status()
        assert settings.load().dingtalk.mode == "dws"
        check_zones()
        client.post(DING + "disconnect", json={}).raise_for_status()
        assert not settings.load().dingtalk.enabled
        check_zones()


@pytest.mark.parametrize("platform,binary", [("dingtalk", "dws"), ("feishu", "lark-cli")])
async def test_event_route_shutdown_and_restart(runtime, tmp_path, platform, binary):
    fake(tmp_path, binary)
    m = runtime.cli_manager
    before = runtime.hosting_store.rows("SELECT * FROM connector_agent_bindings")
    q = asyncio.Queue()
    runtime.clients.add(q)
    s = await m.connect(platform)
    assert s.connection_status == "connected" and s.pid and s.connected_at_ms
    pid = s.pid
    await wait_for(lambda: s.events_received == 1)
    assert (
        s.last_event_at_ms
        and runtime.audit.recent()["decisions"][0]["reason_code"] == "UNBOUND_CONNECTOR"
    )
    assert (await m.connect(platform)).pid == pid
    expected = (
        [
            "--profile",
            "demo:one",
            "event",
            "consume",
            "user_im_message_receive_o2o_all",
            "user_im_message_receive_at",
            "user_im_message_receive_group_all",
            "user_card_action_triggered",
            "--flatten",
            "-f",
            "ndjson",
        ]
        if platform == "dingtalk"
        else ["event", "consume", "im.message.receive_v1", "--as", "bot"]
    )
    assert expected in calls(tmp_path)
    statuses = [
        e["status"]["connection_status"]
        for e in [q.get_nowait() for _ in range(q.qsize())]
        if e["type"] == "cli_connector_status"
    ]
    assert statuses.index("connecting") < statuses.index("connected")
    config = runtime.folder / "workspace.yaml"
    saved = config.read_bytes()
    assert b"synthetic-private" not in saved
    await runtime.stop()
    assert (tmp_path / "term").read_text() == "SIGTERM"
    assert saved == config.read_bytes() and not s.pid
    await runtime.start()
    await wait_for(lambda: s.connection_status == "connected")
    assert s.pid != pid
    await m.disconnect(platform)
    assert s.connection_status == "disconnected" and not getattr(Settings().load(), platform).enabled
    assert runtime.hosting_store.rows("SELECT * FROM connector_agent_bindings") == before


@pytest.mark.parametrize(
    "mode,code",
    [("timeout", "CLI_CONNECT_FAILED"), ("fail", "CLI_CONNECT_FAILED"), ("auth", "CLI_NEEDS_AUTH")],
)
async def test_ready_gate(runtime, tmp_path, mode, code, monkeypatch):
    fake(tmp_path, mode=mode)
    monkeypatch.setattr(cli, "READY_TIMEOUT_SEC", 0.35)
    m = runtime.cli_manager
    original = runtime.ws.model_copy(deep=True)
    config = runtime.folder / "workspace.yaml"
    saved = config.read_bytes()
    with pytest.raises(HostingError) as caught:
        await m.connect("dingtalk")
    assert caught.value.code == code
    assert not runtime.connectors.get("dingtalk").connected and not m._procs["dingtalk"]
    assert "synthetic-private" not in str(m.status("dingtalk"))
    assert runtime.ws == original and config.read_bytes() == saved


async def test_failed_cli_switch_preserves_active_webhook(runtime, tmp_path):
    fake(tmp_path, "lark-cli", mode="auth")
    conn = runtime.connectors.get("feishu")
    conn.config.enabled = conn.connected = True
    conn.config.verification_token_ref = "${EXAMPLE_WEBHOOK_TOKEN}"
    runtime.settings.save(runtime.ws)
    original = conn.config.model_copy()
    config = runtime.folder / "workspace.yaml"
    saved = config.read_bytes()
    with pytest.raises(HostingError) as caught:
        await runtime.cli_manager.connect("feishu", identity="user")
    assert caught.value.code == "CLI_NEEDS_AUTH"
    assert conn.connected and conn.config == runtime.ws.feishu == original
    assert config.read_bytes() == saved


async def test_failed_profile_switch_keeps_saved_selection(runtime, tmp_path):
    fake(tmp_path, auth=PROFILES)
    m = runtime.cli_manager
    s = await m.connect("dingtalk", profile="demo:one")
    saved = (runtime.folder / "workspace.yaml").read_bytes()
    fake(tmp_path, auth=PROFILES, mode="fail")
    with pytest.raises(HostingError) as caught:
        await m.connect("dingtalk", profile="demo:two")
    assert caught.value.code == "CLI_CONNECT_FAILED"
    assert s.selected_profile == runtime.ws.dingtalk.cli_profile == "demo:one"
    assert s.account_name == "甲 · 示例"
    assert (runtime.folder / "workspace.yaml").read_bytes() == saved


async def test_stop_during_connect(runtime, tmp_path):
    fake(tmp_path, mode="timeout")
    m = runtime.cli_manager
    task = asyncio.create_task(m.connect("dingtalk"))
    await wait_for(lambda: m._procs["dingtalk"])
    assert not runtime.ws.dingtalk.enabled and runtime.ws.dingtalk.mode == "webhook"
    assert Settings().load().dingtalk == runtime.ws.dingtalk
    await asyncio.wait_for(m.disconnect("dingtalk"), 2)
    with pytest.raises(HostingError):
        await task
    assert m.status("dingtalk").connection_status == "disconnected"


@pytest.mark.parametrize("shutdown", [False, True])
async def test_killed_listener_with_open_pipes(runtime, tmp_path, monkeypatch, shutdown):
    fake(tmp_path)
    m = runtime.cli_manager
    status = await m.probe("dingtalk")
    monkeypatch.setattr(m, "probe", AsyncMock(return_value=status))
    # A detached descendant keeps both pipes open even after SIGKILL reaps the listener.
    killed = asyncio.Event()
    proc = Mock(pid=42, returncode=None, stdout=asyncio.StreamReader(), stderr=asyncio.StreamReader())
    proc.wait = killed.wait
    proc.stderr.feed_data(b"[event] ready\n")
    monkeypatch.setattr(cli, "spawn", AsyncMock(return_value=proc))
    monkeypatch.setattr(cli, "TERMINATE_TIMEOUT_SEC", 0.02)
    killpg = Mock(side_effect=lambda *_: killed.set())
    monkeypatch.setattr(cli.os, "killpg", killpg)
    await m.connect("dingtalk")
    task = asyncio.create_task(m.shutdown() if shutdown else m.disconnect("dingtalk"))
    try:
        await asyncio.wait_for(asyncio.shield(task), 1)
    finally:
        proc.stdout.feed_eof()
        proc.stderr.feed_eof()
        await task
    killpg.assert_called_once_with(proc.pid, signal.SIGKILL)
    assert m._listener_tasks["dingtalk"] is None


@pytest.mark.parametrize("mode", ["exit", "expired"])
async def test_finite_backoff_and_auth_stop(runtime, tmp_path, monkeypatch, mode):
    fake(tmp_path, mode=mode)
    monkeypatch.setattr(cli, "RECONNECT_DELAYS", (0.04, 0.08))
    m = runtime.cli_manager
    m.status("dingtalk").max_reconnect_attempts = 2
    s = await m.connect("dingtalk")
    if mode == "exit":
        await wait_for(lambda: s.connection_status == "reconnecting")
        assert s.next_retry_at_ms
        await wait_for(lambda: s.connection_status == "error")
        assert s.reconnect_attempt == 2
    else:
        await wait_for(lambda: s.connection_status == "needs_auth")
        assert s.auth_status == "needs_auth" and not s.reconnect_attempt
    assert len([c for c in calls(tmp_path) if "consume" in c]) == (3 if mode == "exit" else 1)


def test_npm_fallback_and_concurrency(client, tmp_path):
    fake(tmp_path, "template", auth=LARK)
    executable(
        tmp_path / "npm",
        """
import os,sys,time,shutil
from pathlib import Path
home=Path.home()
assert sys.argv[1:3]==["install","-g"] and sys.argv[-1]=="@larksuite/cli"
if "--prefix" not in sys.argv:
    time.sleep(.18)
    print("EACCES refreshToken=synthetic-private",file=sys.stderr)
    sys.exit(1)
assert sys.argv[4]==str(home/".local")
folder=home/".local/bin"
folder.mkdir(parents=True)
shutil.copy(home/"template",folder/"lark-cli")
""",
    )
    first = client.post(FEISHU + "install", json={})
    assert first.status_code == 202 and first.json()["status"]["install_status"] == "installing"
    second = client.post(FEISHU + "install", json={})
    assert second.status_code == 409 and second.json()["code"] == "CLI_INSTALL_IN_PROGRESS"
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        s = client.get(STATUS).json()["items"][1]
        if s["install_status"] != "installing":
            break
        time.sleep(0.025)
    assert s["install_status"] == "installed" and s["version"] == "1.2.3-beta"
    assert s["binary_path"] == str(tmp_path / ".local/bin/lark-cli")
    assert "synthetic-private" not in str(s) and "EACCES" in str(s["install_log_tail"])


async def test_install_failed_and_sanitized(runtime, monkeypatch):
    m = runtime.cli_manager
    s = await m.start_install("feishu")
    await m._install_tasks["feishu"]
    assert s.install_status == "failed" and "npm" in s.install_error
    monkeypatch.setattr(
        cli,
        "DWS_INSTALL_CMD",
        (
            sys.executable,
            "-c",
            "import sys\nfor i in range(35):print('x'*250)\nprint('secret=synthetic-private')\nsys.exit(3)",
        ),
    )
    s = await m.start_install("dingtalk")
    await m._install_tasks["dingtalk"]
    assert s.install_status == "failed" and len(s.install_log_tail) == 30
    assert max(map(len, s.install_log_tail)) <= 240 and "synthetic-private" not in str(s)


async def test_lark_messages(tmp_path, monkeypatch):
    fake(tmp_path, "lark-cli")
    monkeypatch.setenv("FEISHU_OWNER_ID", "me")
    conn = FeishuConnector(config=FeishuConfig(mode="cli"))
    conn.set_cli_runtime(identities=["user"])
    assert conn.capabilities().personal_identity and conn.capabilities().supports_media_download
    for mid in ("me", {"open_id": "me"}):
        e = conn.parse_cli(
            {**MESSAGE, "chat_type": "group", "mentions": [{"id": mid}], "content": '{"text":"测试"}'}
        )
        assert e.text == "测试" and e.is_mention_owner and e.conversation_type == "group"
    assert (
        conn.parse_cli(
            {
                "header": {"event_type": "im.message.receive_v1", "event_id": "e"},
                "event": {
                    "message": {**MESSAGE, "content": '{"text":"v2"}'},
                    "sender": {"sender_id": {"open_id": "guest"}},
                },
            }
        ).text
        == "v2"
    )
    message = OutboundMessage(event=e, text="回复", idempotency_key="k" * 64)
    for mid in ("msg", ""):
        e.message_id = mid
        assert (await conn.send_reply(message)).status == "SENT"
    assert (await conn.fetch_history("room"))[0].message_id == "msg"
    with pytest.raises(ValueError, match="禁止标记已读"):
        await conn.fetch_history("room", mark_as_read=True)
    tail = ["--text", "回复", "--idempotency-key", "k" * 50, "--format", "json"]
    assert calls(tmp_path) == [
        ["im", "+messages-reply", "--message-id", "msg", *tail],
        ["im", "+messages-send", "--chat-id", "room", *tail],
        [
            "im",
            "+chat-messages-list",
            "--chat-id",
            "room",
            "--order",
            "desc",
            "--page-size",
            "15",
            "--format",
            "json",
        ],
    ]
    conn._run_cli = AsyncMock(
        side_effect=[{"code": 2}, {}, {"data": {"message_id": "sent"}}, TimeoutError]
    )
    for expected in ("FAILED", "DELIVERY_UNKNOWN", "SENT"):
        assert (await conn.send_reply(message)).status == expected
    assert await conn.fetch_history("room") == []


async def test_lark_history_skips_malformed_rows(monkeypatch):
    monkeypatch.setenv("FEISHU_OWNER_ID", "me")
    conn = FeishuConnector(config=FeishuConfig(mode="cli"))
    rows = [
        MESSAGE,
        {"message_id": "missing-sender", "deleted": True},
        None,
        {**MESSAGE, "chat_id": "elsewhere"},
        {**MESSAGE, "message_id": "owner", "sender_id": "me"},
    ]
    conn._run_cli = AsyncMock(return_value={"data": {"messages": rows}})
    history = await conn.fetch_history("room")
    assert [event.message_id for event in history] == ["msg", "owner"]
    assert await conn.takeover([history[0]]) == "OWNER_REPLIED"


@pytest.mark.parametrize("identity", ["user", "bot", "auto"])
async def test_lark_connected_identity_used_for_messages(runtime, tmp_path, identity):
    fake(tmp_path, "lark-cli")
    await runtime.cli_manager.connect("feishu", identity=identity)
    conn = runtime.connectors.get("feishu")
    event = conn.parse_cli(MESSAGE)
    for mid in ("msg", ""):
        event.message_id = mid
        message = OutboundMessage(event=event, text="回复", idempotency_key="unique")
        assert (await conn.send_reply(message)).status == "SENT"
    assert await conn.fetch_history("room")
    commands = [args for args in calls(tmp_path) if args[0] == "im"]
    assert [args[1] for args in commands] == [
        "+messages-reply",
        "+messages-send",
        "+chat-messages-list",
    ]
    for args in commands:
        if identity == "auto":
            assert "--as" not in args
        else:
            assert args.count("--as") == 1 and args[args.index("--as") + 1] == identity


async def test_disconnect_cancels_pending_without_rebinding(runtime, tmp_path):
    fake(tmp_path, "lark-cli")
    runtime.hosting.bind_connector("feishu", "mock")
    runtime.connectors.get("feishu").send_reply = AsyncMock()
    await runtime.cli_manager.connect("feishu")
    await wait_for(lambda: ("feishu", "room") in runtime.scheduler.pending)
    await runtime.cli_manager.disconnect("feishu")
    assert runtime.hosting.resolve_route("feishu")["agent_id"] == "mock"
    assert not runtime.scheduler.pending
    assert runtime.audit.recent()["decisions"][0]["reason_code"] == "CONNECTOR_DISCONNECTED"
    runtime.connectors.get("feishu").send_reply.assert_not_awaited()


async def test_before_ready_does_not_dispatch(runtime, tmp_path):
    executable(
        tmp_path / "lark-cli",
        f"""
import sys,json
if "--version" in sys.argv:print("v1.0.0")
elif "auth" in sys.argv:print(json.dumps({LARK!r}))
else:
    print(json.dumps({MESSAGE!r}),flush=True)
    print("unauthorized",file=sys.stderr,flush=True)
""",
    )
    with pytest.raises(HostingError):
        await runtime.cli_manager.connect("feishu")
    assert runtime.audit.counts()["events"] == 0
    assert runtime.cli_manager.status("feishu").connection_status == "needs_auth"


async def test_connect_existing_stopped_binding_and_auth_required(runtime, tmp_path):
    fake(tmp_path, "lark-cli", auth="not logged in")
    runtime.hosting.bind_connector("feishu", "mock")
    await runtime.hosting.stop("mock")
    with pytest.raises(HostingError) as error:
        await runtime.cli_manager.connect("feishu")
    assert error.value.code == "CLI_NEEDS_AUTH"
    fake(tmp_path, "lark-cli")
    await runtime.cli_manager.connect("feishu", identity="user")
    await wait_for(lambda: runtime.audit.counts()["decisions"] > 0)
    assert runtime.audit.recent()["decisions"][0]["reason_code"] == "BOUND_AGENT_NOT_RUNNING"
    assert ["event", "consume", "im.message.receive_v1", "--as", "user"] in calls(tmp_path)
    assert runtime.hosting.resolve_route("feishu")["agent_id"] == "mock"


async def test_duplicate_secrets_dropped_from_display_fields(runtime, tmp_path, monkeypatch):
    monkeypatch.setenv("EXAMPLE_API_KEY", "env-private-secret")
    fake(
        tmp_path,
        auth=[
            {
                **PROFILES[0],
                "accessToken": "private-access-value",
                "userName": "private-access-value",
                "corpName": "env-private-secret",
            },
            {"profile": "env-private-secret", "status": "active"},
        ],
    )
    fake(tmp_path, "lark-cli", auth={**LARK, "name": "synthetic-private"})
    d, l = await runtime.cli_manager.probe_all()
    assert len(d.profiles) == 1
    for hidden in ("synthetic-private", "private-access-value", "env-private-secret"):
        assert hidden not in d.model_dump_json() + l.model_dump_json()


async def test_dws_install_is_reprobed_locally(runtime, tmp_path, monkeypatch):
    executable(
        tmp_path / "seed",
        f"""
import json,sys
if "--version" in sys.argv:print("v2.3.4")
else:print(json.dumps({[PROFILES[0]]!r}))
""",
    )
    install = executable(
        tmp_path / "installer",
        """
import shutil
from pathlib import Path
home=Path.home()
folder=home/".local/bin"
folder.mkdir(parents=True)
shutil.copy(home/"seed",folder/"dws")
""",
    )
    monkeypatch.setattr(cli, "DWS_INSTALL_CMD", (str(install),))
    s = await runtime.cli_manager.start_install("dingtalk")
    await runtime.cli_manager._install_tasks["dingtalk"]
    assert s.install_status == "installed" and s.version == "2.3.4" and s.auth_status == "authenticated"


async def test_interrupt_backoff(runtime, tmp_path):
    fake(tmp_path, mode="exit")
    m = runtime.cli_manager
    s = await m.connect("dingtalk")
    await wait_for(lambda: s.connection_status == "reconnecting")
    await asyncio.wait_for(m.disconnect("dingtalk"), 1)
    assert s.connection_status == "disconnected" and not s.next_retry_at_ms


async def test_profile_change_replaces_listener(runtime, tmp_path):
    fake(tmp_path, auth={"profiles": PROFILES})
    m = runtime.cli_manager
    s = await m.connect("dingtalk", profile="demo:one")
    pid = s.pid
    await m.connect("dingtalk", profile="demo:two")
    assert s.pid != pid and s.selected_profile == "demo:two"
    assert (tmp_path / "term").read_text() == "SIGTERM"
    assert Settings().load().dingtalk.cli_profile == "demo:two"
