import asyncio
import socket

import pytest
from fastapi.testclient import TestClient
from twinforge.api import create_app
from twinforge.config import Settings
from twinforge.runtime import Runtime


def pytest_configure():
    # Some network-isolated runners block even asyncio's socketpair wakeup.
    try:
        reader, writer = socket.socketpair()
        with reader, writer:
            writer.send(b"\0")
    except PermissionError:
        import uvloop

        asyncio.set_event_loop_policy(uvloop.EventLoopPolicy())


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("TWINFORGE_HOME", str(tmp_path / "home"))
    # Never invoke installed agents or use machine credentials in the test suite.
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / ".codex"))
    for name in (
        "TWINFORGE_CODEX_MODELS_CACHE",
        "TWINFORGE_CHATGPT_CODEX_PATH",
        "TWINFORGE_OPENBOT_RUNTIMES_DIR",
        "TWINFORGE_MODEL_DISCOVERY_TIMEOUT",
        "TWINFORGE_CLI_MODEL_DISCOVERY_TIMEOUT",
        "TWINFORGE_ACP_MODEL_DISCOVERY_TIMEOUT",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
        "XDG_STATE_HOME",
        "CLAUDE_CONFIG_DIR",
        "HERMES_HOME",
        "OPENCODE_CONFIG",
        "OPENCODE_CONFIG_DIR",
        "MA_WORKSPACE_TOKEN",
        "MA_TEST_TOKEN",
        "GEMINI_API_KEY",
        "OPENAI_API_KEY",
        "CODEX_API_KEY",
        "ANTHROPIC_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
async def runtime():
    settings = Settings()
    r = Runtime(settings, settings.load())
    await r.start()
    try:
        yield r
    finally:
        await r.stop()


@pytest.fixture
def client():
    with TestClient(create_app()) as c:
        yield c
