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
    monkeypatch.setenv("TWINFORGE_AGENT_TARGETS_HOME", str(tmp_path / "targets"))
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


@pytest.fixture
def reply_vault(tmp_path):
    """A disposable mix of internal pages, private style and an external-safe contact."""
    import yaml

    root = tmp_path / "reply-vault"
    for folder in ("people", "projects", "profile"):
        (root / folder).mkdir(parents=True)

    def page(uid, name, body, *, aliases=(), edges=(), scope="workspace_internal"):
        relationships = [
            {
                "predicate": label,
                "object": target,
                "evidence": evidence,
                "confidence": "high",
                "status": "confirmed",
                "verification": "user_confirmed",
                "as_of": "2026-08-20",
            }
            for label, target, evidence in edges
        ]
        meta = {
            "id": uid,
            "name": name,
            "aliases": list(aliases),
            "disclosure_scope": scope,
            "graph": {"relationships": relationships},
        }
        (root / (uid + ".md")).write_text(
            "---\n" + yaml.safe_dump(meta, allow_unicode=True) + "---\n" + body
        )

    page(
        "people/owner",
        "owner",
        "",
        edges=[
            ("同事", "people/a", "内部协作证据"),
            ("上级", "people/c", "内部汇报关系"),
            ("客户", "people/d", "内部客户资料"),
        ],
    )
    page(
        "people/a",
        "colleague_a",
        """职位：原型设计
称呼习惯：搭档
口吻：直接自然
常用表达：好嘞
表达样本：没问题
句长偏好：尽量一句话
标点与表情：少用感叹号
沟通忌讳：别用敬语
关系亲疏：熟悉
## 与主人的往来事实
合成样稿待复核
## 历史约定
周五上午交稿
""",
        aliases=("peer-demo", "sender-demo"),
    )
    page("people/b", "colleague_b", "职责：验收")
    page("people/c", "manager_c", "背景信息：合成项目管理")
    page(
        "people/d",
        "client_d",
        "主人对该人的总结：内部记录\n表达样本：专属表达\n与主人的往来事实：内部摘要",
        scope="external_safe",
        aliases=("客户内部代号",),
    )
    page("people/private", "private_person", "要点：仅自己可见", scope="owner_only")
    page("projects/bridge", "星桥项目", "项目交付清单")
    (root / "profile/boundaries.md").write_text("内部工作边界")
    (root / "profile/style.md").write_text("偏爱自然短句。")
    return root
