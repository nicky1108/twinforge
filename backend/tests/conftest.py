import pytest
from fastapi.testclient import TestClient
from twinforge.api import create_app
from twinforge.config import Settings
from twinforge.runtime import Runtime


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("TWINFORGE_HOME", str(tmp_path / "home"))
    # Never invoke installed agents or use machine credentials in the test suite.
    monkeypatch.setenv("PATH", str(tmp_path))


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
