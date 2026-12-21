"""All writable vaults are temporary. No model or external service is required."""

import asyncio
import json
import os
from unittest.mock import AsyncMock

import pytest
import yaml
from twinforge.api import GraphConfigUpdate
from twinforge.config import Settings, sample_graph
from twinforge.context import markdown
from twinforge.context.curation import MAX_SOURCE, GraphCurator
from twinforge.context.vault_paths import VAULT_SKELETON_DIRS, validate_vault_path
from twinforge.context.vault_writer import END, START, GraphVaultWriter, atomic_write_text
from twinforge.storage import HostingError

CONFIG = "/api/graph/config"
BROWSE = "/api/graph/browse"
AUTO = "/api/graph/curate/auto"


def snapshot(folder):
    return {
        p: (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
        for p in [folder, *folder.rglob("*")]
    }


def switch(client, vault, **fields):
    res = client.put(CONFIG, json={"vault_path": str(vault), **fields})
    res.raise_for_status()
    return res.json()


async def select(runtime, vault, **fields):
    return await runtime.update_graph_config(
        GraphConfigUpdate(vault_path=str(vault), create_if_missing=True, **fields)
    )


async def wait_for(condition):
    async with asyncio.timeout(3):
        while not condition():
            await asyncio.sleep(0.01)


@pytest.mark.parametrize(
    "path",
    [
        "",
        ".",
        "../escape",
        "relative/path",
        "/",
        "~",
        "/System",
        "/usr",
        "/etc",
        "/private/etc",
        "/var",
        "/var/log",
        "/private/var/db",
        "/Library",
        "/Applications",
        "/proc",
        "/sys",
        "/dev",
        "~/.ssh",
        "~/.gnupg",
        "~/.aws",
        "~/.config/demo",
        "~/.twinforge",
        "~/home",
        "~/home/workspaces",
        "~/token:secret",
        "~/a\x00b",
        "~/a\nb",
        "~/graph/../new",
        "/tmp",
        "/home",
        "/Users",
    ],
)
def test_forbidden_paths(path, tmp_path):
    with pytest.raises(HostingError) as caught:
        validate_vault_path(path, settings_home=tmp_path / "home")
    assert caught.value.code == "INVALID_VAULT_PATH"


def test_symlink_file_and_api_boundaries(client, tmp_path):
    (tmp_path / "file").touch()
    (tmp_path / "link").symlink_to(tmp_path)
    stored = Settings().directory("default") / "workspace.yaml"
    original = stored.read_bytes()
    for value in ("file", "link", "link/child", "home", "home/secret", ".aws/keys"):
        res = client.put(CONFIG, json={"vault_path": str(tmp_path / value), "create_if_missing": True})
        assert res.status_code == 400 and res.json()["code"] == "INVALID_VAULT_PATH"
        assert client.get(BROWSE, params={"path": str(tmp_path / value)}).status_code == 400
    assert client.put(CONFIG, json={"vault_path": "~/missing"}).json()["code"] == "VAULT_PATH_NOT_FOUND"
    assert not (tmp_path / "child").exists() and not (tmp_path / "home/secret").exists()
    assert stored.read_bytes() == original
    assert client.put(CONFIG, json={"arbitrary": "ignored"}).status_code == 422
    assert client.post(AUTO, json={"wait": True, "token": "private"}).status_code == 422
    assert client.get(BROWSE, headers={"origin": "https://example.org"}).status_code == 403
    assert client.put(CONFIG, content="{}").status_code == 415
    assert client.get(BROWSE, params={"path": "relative"}).status_code == 400


def test_browse_config_and_hot_switch(client, tmp_path):
    for name in (".aws", ".ssh", ".hidden", "graph-a", "graph-b"):
        (tmp_path / name).mkdir()
    (tmp_path / "graph-a/FORMAT.md").touch()
    (tmp_path / "link").symlink_to(tmp_path / "graph-a")
    listing = client.get(BROWSE).json()
    assert listing["home_path"] == str(tmp_path) and not listing["selectable"]
    assert "主目录" in listing["select_block_reason"]
    assert [e["name"] for e in listing["entries"]] == ["graph-a", "graph-b"]
    assert listing["entries"][0]["is_vault_like"] and listing["entries"][0]["selectable"]
    assert not listing["entries"][1]["is_vault_like"]
    assert [e["name"] for e in client.get(BROWSE + "?show_hidden=true").json()["entries"]] == [
        ".hidden",
        "graph-a",
        "graph-b",
    ]
    runtime = client.app.state.runtimes["default"]
    old = runtime.graph
    with client.websocket_connect("/ws/events") as ws:
        assert ws.receive_json()["type"] == "connected"
        data = switch(client, "~/my-vault", create_if_missing=True, auto_curate_on_agent_start=False)
        event = ws.receive_json()
    vault = tmp_path / "my-vault"
    assert {p.name for p in vault.iterdir()} == set(VAULT_SKELETON_DIRS)
    assert event["type"] == "graph_config_updated" and event["vault_path"] == str(vault)
    assert data["writable"] and data["curation"]["status"] == "idle"
    assert runtime.graph is runtime.scheduler.graph and old is not runtime.graph
    assert Settings().load().vault_path == vault and not Settings().load().auto_curate_on_agent_start
    assert client.get("/api/health").json()["graph"]["entities"] == 0
    assert not client.get("/api/context/workbench").json()["entity_stats"]
    assert client.put(CONFIG, json={"auto_curate_on_agent_start": True}).json()[
        "auto_curate_on_agent_start"
    ]
    switch(client, "~/bare", create_if_missing=True, init_skeleton=False)
    assert not list((tmp_path / "bare").iterdir())
    for i in range(201):
        (tmp_path / "bare" / str(i)).mkdir()
    data = client.get(BROWSE, params={"path": "~/bare"}).json()
    assert len(data["entries"]) == 200 and data["truncated"]


def test_sample_is_read_only_and_alias_compatible(client):
    root = sample_graph()
    before = snapshot(root)
    runtime = client.app.state.runtimes["default"]
    status = client.get(CONFIG).json()
    assert status["is_sample_graph"] and not status["writable"] and status["auto_curate_on_agent_start"]
    assert status["curation"]["status"] == "skipped_readonly"
    assert not runtime.hosting._handles["mock"].transport.invocations
    res = client.post(AUTO, json={})
    assert res.status_code == 409 and res.json()["code"] == "VAULT_READONLY_SAMPLE"
    for endpoint in ("/api/context/curate", "/api/graph/curate"):
        res = client.post(endpoint, json={"source_text": "测试内容"})
        assert res.json()["ok"] and res.json()["model_slot"] == "graph_model"
    with pytest.raises(HostingError):
        GraphVaultWriter(root, set(), runtime.settings.home)
    assert snapshot(root) == before


def test_manual_atomic_idempotent_index_and_restore(client, tmp_path):
    vault = tmp_path / "vault"
    switch(client, vault, create_if_missing=True)
    for name in ("notes.md", "FORMAT.md", "unrelated.bin"):
        (vault / name).write_bytes(b"handwritten")
    with client.websocket_connect("/ws/events") as ws:
        ws.receive_json()
        res = client.post(AUTO, json={})
        assert res.status_code == 200, res.text
        started, done = ws.receive_json(), ws.receive_json()
    assert started["curation"]["status"] == "running"
    data = res.json()
    c = data["curation"]
    assert done["type"] == "graph_curation_updated" and done["curation"] == c
    assert data["index_status"] == {"entities": 2, "relationships": 1, "warnings": []}
    assert c["entities_created"] == 2 and c["relationships_added"] == 1 and c["insights_count"] == 1
    assert c["trigger"] == "manual" and c["status"] == "completed" and c["model_used"] == "mock-fast"
    assert len(c["written_files"]) == 4
    assert all((vault / name).stat().st_mode & 0o777 == 0o600 for name in c["written_files"])
    assert client.get("/api/context/search", params={"q": "示例人物"}).json()["items"]
    assert "示例项目" in client.get("/api/context/workbench").text
    assert c["run_id"] == json.loads((vault / "graph/curation-summary.json").read_text())["run_id"]
    report = (vault / "graph/auto-insights.md").read_text()
    assert "核对项目成员" in report and "graph_model" in report and "people/example-person.md" in report
    pages = snapshot(vault / "people") | snapshot(vault / "projects")
    again = client.post(AUTO).json()["curation"]
    assert again["entities_created"] == again["entities_updated"] == again["relationships_added"] == 0
    assert again["written_files"] == ["graph/auto-insights.md", "graph/curation-summary.json"]
    assert snapshot(vault / "people") | snapshot(vault / "projects") == pages
    assert all(
        (vault / name).read_bytes() == b"handwritten"
        for name in ("notes.md", "FORMAT.md", "unrelated.bin")
    )
    assert switch(client, sample_graph())["curation"]["status"] == "idle"
    assert switch(client, vault)["curation"] == again
    assert not list(vault.rglob(".twinforge-tmp-*"))


async def test_agent_hook_graph_slot_concurrency_and_stop(runtime, tmp_path, monkeypatch):
    root = tmp_path / "vault"
    await select(runtime, root)
    await runtime.hosting.stop("mock")
    await runtime.hosting.update_models("mock", reply_model="reply-test", graph_model="graph-test")
    gate = asyncio.Event()
    started = asyncio.Event()
    original = GraphCurator.curate_workspace

    async def delayed(*args, **kwargs):
        started.set()
        await gate.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(GraphCurator, "curate_workspace", delayed)
    await asyncio.wait_for(runtime.hosting.start("mock"), 1)
    await asyncio.wait_for(started.wait(), 1)
    assert runtime.curation_status.status == "running"
    assert not (await runtime.trigger_auto_curation("agent_start"))["started"]
    assert (await runtime.hosting.start("mock"))["already_running"]
    with pytest.raises(HostingError) as caught:
        await select(runtime, tmp_path / "other")
    assert caught.value.code == "CURATION_IN_PROGRESS" and not (tmp_path / "other").exists()
    with pytest.raises(HostingError) as caught:
        await runtime.trigger_auto_curation("manual")
    assert caught.value.code == "CURATION_IN_PROGRESS"
    gate.set()
    await runtime._curation_task
    assert (
        runtime.curation_status.status == "completed"
        and runtime.curation_status.trigger == "agent_start"
    )
    assert runtime.curation_status.model_used == "graph-test"
    invocations = runtime.hosting._handles["mock"].transport.invocations
    assert len(invocations) == 1 and invocations[0]["model_slot"] == "graph_model"
    await runtime.hosting.stop("mock")
    await runtime.update_graph_config(GraphConfigUpdate(auto_curate_on_agent_start=False))
    before = snapshot(root)
    await runtime.hosting.start("mock")
    await wait_for(lambda: runtime.curation_status.status == "skipped_disabled")
    assert snapshot(root) == before and not runtime.hosting._handles["mock"].transport.invocations


def test_manual_async_guard_and_no_running_agent(client, tmp_path, monkeypatch):
    switch(client, tmp_path / "vault", create_if_missing=True)
    runtime = client.app.state.runtimes["default"]
    gate = asyncio.Event()

    async def slow(*args, **kwargs):
        await gate.wait()
        raise RuntimeError("sensitive-internal-error")

    monkeypatch.setattr(GraphCurator, "curate_workspace", slow)
    res = client.post(AUTO, json={"wait": False})
    assert res.status_code == 202 and res.json()["curation"]["status"] == "running"
    conflict = client.post(AUTO)
    assert conflict.status_code == 409 and conflict.json()["code"] == "CURATION_IN_PROGRESS"
    assert client.put(CONFIG, json={"vault_path": str(sample_graph())}).status_code == 409
    client.portal.call(gate.set)
    client.portal.call(wait_for, lambda: runtime.curation_status.status == "failed")
    assert "sensitive-internal-error" not in client.get(CONFIG).text
    assert client.post(AUTO).status_code == 502
    client.post("/api/agents/mock/stop")
    assert client.post(AUTO).json()["code"] == "NO_RUNNING_AGENT"


async def test_merge_preserves_body_and_confirmed_relation(runtime, tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    people = vault / "people"
    people.mkdir(parents=True)
    page = people / "saved.md"
    old = {
        "predicate": "参与",
        "object": "[[项目甲|甲]]",
        "status": "confirmed",
        "verification": "user_confirmed",
        "confidence": "high",
        "as_of": "2026-01-01",
        "evidence": "手动确认",
    }
    meta = {
        "id": "people/member",
        "name": "成员",
        "aliases": ["Alias"],
        "custom": {"key": ["内容", 7]},
        "graph": {"relationships": [old], "other": True},
        "disclosure_scope": "owner_only",
    }
    prefix = "# 我写的标题  \r\n\r\n段落一\r\n"
    suffix = "\r\n\r\n第二段，保留空格。  \r\n"
    raw = "---\r\n" + yaml.safe_dump(meta, allow_unicode=True).replace("\n", "\r\n") + "---\r\n"
    page.write_bytes((raw + prefix + START + "\r\n旧内容\r\n" + END + suffix).encode())
    (vault / "projects").mkdir()
    (vault / "projects/a.md").write_text("---\nname: 项目甲\n---\n保留原文")
    await select(runtime, vault)
    backend = runtime.hosting._handles["mock"].transport
    original = backend.generate
    monkeypatch.setenv("EXAMPLE_SECRET", "opaque-private-value")

    async def propose(req):
        assert req.role == "graph_curation" and req.session == "graph_auto_curation"
        assert len(req.user_payload) <= MAX_SOURCE and "opaque-private-value" not in req.user_payload
        response = await original(req)
        response.proposals = {
            "entities": [
                {
                    "type": "person",
                    "name": "alias",
                    "aliases": ["新别名", "Alias"],
                    "summary": "替换摘要",
                    "facts": ["事实", "token=synthetic-private", "opaque-private-value"],
                    "secret": "discard",
                },
                {"type": "project", "name": "项目乙", "slug": "../../a"},
                {"type": "invalid", "name": "无效"},
            ],
            "relationships": [
                {"subject": "成员", "object": "projects/a", "predicate": "参与", "confidence": "low"},
                {
                    "subject": "新别名",
                    "object": "项目乙",
                    "predicate": "参与",
                    "confidence": "high",
                    "status": "confirmed",
                    "verification": "user_confirmed",
                },
                {"subject": "成员", "object": "项目乙", "predicate": "非法"},
            ],
            "insights": [
                {"title": "要点", "summary": "refreshToken=synthetic-private", "extra": "discard"}
            ],
        }
        return response

    monkeypatch.setattr(backend, "generate", propose)
    monkeypatch.setattr(
        runtime.knowledge,
        "search",
        lambda *a, **kw: [{"snippet": "opaque-private-value" + "a" * 500}] * 15,
    )
    await runtime.trigger_auto_curation("manual", wait=True)
    c = runtime.curation_status
    assert c.entities_updated == 1 and c.entities_created == 1 and c.relationships_added == 1
    assert c.warnings and runtime.index_status == {"entities": 3, "relationships": 2, "warnings": []}
    assert (vault / "projects/a.md").read_text().endswith("保留原文")
    assert list((vault / "projects").glob("a-*.md"))
    text = page.read_bytes().decode()
    assert prefix + START in text and END + suffix in text and "旧内容" not in text
    assert "替换摘要" in text and text.count(START) == 1
    updated, _ = markdown(page.read_text())
    assert updated["custom"] == meta["custom"] and updated["disclosure_scope"] == "owner_only"
    assert updated["aliases"] == ["Alias", "新别名"] and updated["graph"]["other"]
    saved, new = updated["graph"]["relationships"]
    assert saved == old and new["status"] == new["verification"] == "inferred"
    assert new["confidence"] == "medium" and new["evidence"]
    files = "\n".join(p.read_text() for p in vault.rglob("*") if p.is_file())
    for value in ("synthetic-private", "opaque-private-value", "discard"):
        assert value not in files
    before = snapshot(people)
    await runtime.trigger_auto_curation("manual", wait=True)
    assert runtime.curation_status.entities_updated == 0 and snapshot(people) == before


@pytest.mark.parametrize(
    "rel", ["graph", "people", "graph/curation-summary.json", "graph/auto-insights.md"]
)
def test_no_write_through_symlinks(client, tmp_path, rel):
    vault = tmp_path / "vault"
    outside = tmp_path / "outside"
    outside.mkdir()
    target = vault / rel
    target.parent.mkdir(parents=True)
    if target.suffix:
        outside = outside / "user-file"
        outside.write_text("user")
    target.symlink_to(outside)
    before = snapshot(tmp_path / "outside")
    switch(client, vault)
    res = client.post(AUTO)
    assert res.status_code == 400 and res.json()["code"] == "VAULT_NOT_WRITABLE"
    assert snapshot(tmp_path / "outside") == before and target.is_symlink()


def test_atomic_failure_preserves_original(tmp_path, monkeypatch):
    file = tmp_path / "original.md"
    file.write_bytes(b"original")

    def failure(source, target):
        assert source.parent == file.parent and target == file and source.read_text() == "new"
        raise OSError

    monkeypatch.setattr(os, "replace", failure)
    with pytest.raises(OSError):
        atomic_write_text(file, "new")
    assert file.read_bytes() == b"original" and list(tmp_path.iterdir()) == [file]


async def test_agent_stopped_while_generating(runtime, tmp_path):
    await select(runtime, tmp_path / "vault")
    backend = runtime.hosting._handles["mock"].transport
    started = asyncio.Event()

    async def hang(*_):
        started.set()
        await asyncio.Event().wait()

    backend.generate = AsyncMock(side_effect=hang)
    await runtime.trigger_auto_curation("manual")
    await asyncio.wait_for(started.wait(), 2)
    await runtime.hosting.stop("mock")
    await runtime._curation_task
    assert runtime.curation_status.status == "failed"
    assert not (tmp_path / "vault/graph/curation-summary.json").exists()


def test_reports_never_replace_unrelated_notes(client, tmp_path):
    vault = tmp_path / "personal"
    switch(client, vault, create_if_missing=True)
    report = vault / "graph/auto-insights.md"
    summary = vault / "graph/curation-summary.json"
    report.write_text("# 我的手写报告\n")
    assert client.post(AUTO).status_code == 200
    report.write_text(report.read_text() + "\n## 用户结语")
    assert client.post(AUTO).status_code == 200
    text = report.read_text()
    assert text.startswith("# 我的手写报告") and text.endswith("## 用户结语")
    assert text.count(START) == text.count(END) == 1
    summary.write_text('{"unrelated":true}')
    before = snapshot(vault)
    assert client.post(AUTO).status_code == 400
    assert snapshot(vault) == before


async def test_commit_is_shielded_during_shutdown(runtime, tmp_path, monkeypatch):
    import threading

    from twinforge.context import vault_writer

    await select(runtime, tmp_path / "vault")
    enter = threading.Event()
    release = threading.Event()
    original = vault_writer.atomic_write_text

    def pause(path, text):
        enter.set()
        assert release.wait(timeout=4)
        original(path, text)

    monkeypatch.setattr(vault_writer, "atomic_write_text", pause)
    await runtime.trigger_auto_curation("manual")
    await wait_for(enter.is_set)
    shutdown = asyncio.create_task(runtime.stop())
    await wait_for(lambda: runtime._curation_task.cancelling())
    release.set()
    await asyncio.wait_for(shutdown, 3)
    assert runtime.curation_status.status == "completed"
    assert runtime.index_status["entities"] == 2 and not runtime._curation_lock.locked()
    assert (
        json.loads((tmp_path / "vault/graph/curation-summary.json").read_text())["status"]
        == "completed"
    )
