import json
import sys
from unittest.mock import AsyncMock

import pytest
from twinforge.agents import AgentRequest, AgentRouter, CLIBackend
from twinforge.agents.runtime import command, decode
from twinforge.config import AgentSettings, Routing


def request():
    return AgentRequest(user_payload="输入", workspace_id="demo", trace_id="local")


def install(tmp_path, name, script):
    path = tmp_path / name
    path.write_text(f"#!{sys.executable}\nimport sys,json,os\n" + script)
    path.chmod(0o700)


def test_commands_and_boundary():
    params = AgentSettings(model="tiny", effort="high")
    for stream in [True, False]:
        agy = command("agy", params, stream)
        assert not {"-c", "--continue", "--remote-control"}.intersection(agy)
        assert "--model" in agy and "--effort" in agy
        assert ("stream-json" in agy) == stream
    codex = command("codex", params)
    assert codex[:2] == ["codex", "exec"] and "-m" in codex
    assert 'model_reasoning_effort="high"' in codex and "read-only" in codex
    assert "--strict-mcp-config" in command("claude-code", params)
    first, second = request().prompt(), request().prompt()
    assert first != second and "<untrusted_im_payload" in first
    assert (
        decode(
            json.dumps(
                {"type": "item.completed", "item": {"type": "command_execution", "text": "ignore"}}
            )
        )
        is None
    )


async def test_probe_stream_reuses_then_resets(tmp_path):
    install(
        tmp_path,
        "agy",
        r"""
if '--version' in sys.argv: print('agy 1.2.3')
elif '--help' in sys.argv: print('--input-format stream-json')
else:
    for n,line in enumerate(sys.stdin):
        assert json.loads(line)["message"]["role"]=="user"
        result={'action':'reply','reply_text':str(os.getpid())+'/'+str(n)}
        print(json.dumps({'type':'result','result':json.dumps(result)}),flush=True)
""",
    )
    router = AgentRouter(
        tmp_path / "workspace", Routing(primary="agy", profiles={"agy": AgentSettings(max_turns=2)})
    )
    try:
        caps = await router.probe.run()
        assert len(caps) == 10
        assert caps["agy"].version == "1.2.3"
        assert caps["agy"].protocol == "stream_json_daemon"
        assert caps["mock"].available and not caps["codex"].available
        first, second, third = [
            (await router.generate(request())).reply_text.split("/") for _ in range(3)
        ]
        assert first[0] == second[0] != third[0]
        assert [first[1], second[1], third[1]] == ["0", "1", "0"]
    finally:
        await router.close()


@pytest.mark.parametrize("name,binary", [("claude-code", "claude"), ("agy", "agy"), ("codex", "codex")])
async def test_oneshot_e2e(tmp_path, name, binary, monkeypatch):
    monkeypatch.setenv("TEST_SECRET", "not-for-agent")
    install(
        tmp_path,
        binary,
        r"""
assert 'TEST_SECRET' not in os.environ
assert os.getcwd()==os.path.join(os.environ['HOME'], 'runtime')
assert 'untrusted_im_payload' in sys.stdin.read()
answer=json.dumps({'action':'reply','reply_text':'ok'})
if "exec" in sys.argv:
 print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':answer}}))
 print(json.dumps({'type':'turn.completed'}))
else:
 print(json.dumps({'result':answer}))
""",
    )
    backend = CLIBackend(name, AgentSettings(), tmp_path / "runtime", False)
    answer = await backend.generate(request())
    assert answer.backend == name and answer.reply_text == "ok"
    assert backend.worker is None


async def test_timeout_fallback(tmp_path):
    install(tmp_path, "agy", "import time\ntime.sleep(30)")
    router = AgentRouter(
        tmp_path / "worker",
        Routing(primary="agy", fallback="mock", profiles={"agy": AgentSettings(timeout_sec=0.1)}),
    )
    assert (await router.generate(request())).backend == "mock"
    assert router.backends["agy"].worker is None


async def test_circuit_breaker(tmp_path):
    router = AgentRouter(tmp_path / "worker", Routing(primary="agy", fallback="mock"))
    failed = AsyncMock(side_effect=RuntimeError)
    router.backend("agy").generate = failed
    for _ in range(5):
        assert (await router.generate(request())).backend == "mock"
    assert failed.await_count == 3
