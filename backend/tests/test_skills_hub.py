"""Offline upstream protocols and host filesystem boundary tests."""

import base64
import os
from pathlib import Path

import httpx
import pytest
from twinforge.registry.skills_hub import MAX_FILE, SkillsHub
from twinforge.storage import HostingError

HUB = "/api/skills-hub/"
SKILLS = "/api/agents/codex/skills"
DOC = b"---\nname: PDF\ndescription: Read documents\n---\nSee refs/guide.md"
SOURCE = "demo/skills"
REQUEST = {"source": SOURCE, "skill_id": "pdf"}
CATALOG = {
    "skills": [{"source": SOURCE, "skillId": "pdf", "isOfficial": True, "installs": 342, "name": "PDF"}]
}


def file(name, body=DOC):
    return {"name": name, "type": "file", "content": base64.b64encode(body).decode()}


def mock(client, handle):
    ext = client.app.state.runtimes["default"].extensions
    ext.hub.transport = httpx.MockTransport(handle)
    return ext


def test_search_and_cache(client):
    calls = []
    status = 200

    def handle(req):
        calls.append(req.url)
        if not status:
            raise httpx.ReadTimeout("offline")
        return httpx.Response(status, json=CATALOG)

    hub = mock(client, handle).hub
    assert client.get(HUB + "search?q=a").json()["code"] == "QUERY_TOO_SHORT"
    assert client.get(HUB + "search?q=pdf&limit=51").status_code == 422
    for endpoint in ("popular", "search?q=pdf"):
        path = HUB + endpoint
        first = client.get(path).json()
        assert not first["cached"] and first["items"][0]["is_official"]
        assert client.get(path).json()["cached"]
        assert not client.get(path + ("&" if "?" in path else "?") + "refresh=true").json()["cached"]
    assert len(calls) == 4
    assert calls[0].path == "/api/skills/all-time/0" and calls[-1].params["limit"] == "20"
    status = 0
    key = ("popular", 0)
    hub.cache[key] = (0, hub.cache[key][1])
    assert client.get(HUB + "popular").json()["stale"]
    assert client.get(HUB + "search?q=other").status_code == 502
    status = 403
    assert client.get(HUB + "popular?refresh=true").status_code == 429


@pytest.mark.parametrize("chosen", ["skills/pdf", "pdf", "", "custom/entry"])
async def test_directory_order(chosen):
    paths = []

    def handle(req):
        path = req.url.path.partition("/contents")[2].strip("/")
        paths.append(path)
        if path == chosen:
            return httpx.Response(
                200,
                json=[
                    file("skill.md"),
                    file("extra"),
                    {"name": "refs", "type": "dir"},
                    {"name": ".git", "type": "dir"},
                    {"name": "bad", "type": "symlink"},
                ],
            )
        if path.endswith("refs"):
            return httpx.Response(200, json=[file("guide.md", b"help")])
        return httpx.Response(404)

    custom = chosen if chosen.startswith("custom") else None
    path, files, partial = await SkillsHub(httpx.MockTransport(handle)).download(SOURCE, "pdf", custom)
    assert path == chosen
    candidates = ["skills/pdf", "pdf", ""]
    assert paths[:-1] == ([custom] if custom else candidates[: candidates.index(chosen) + 1])
    assert not partial and files["SKILL.md"] == DOC and files["refs/guide.md"] == b"help"
    assert ("extra" in files) == bool(chosen)


def test_partial_fallback(client, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", os.urandom(32).hex())

    def handle(req):
        if req.url.host == "api.github.com":
            assert "authorization" in req.headers
            return httpx.Response(403)
        assert req.url.host == "raw.githubusercontent.com" and "authorization" not in req.headers
        return (
            httpx.Response(200, content=DOC)
            if req.url.path.endswith("/master/pdf/SKILL.md")
            else httpx.Response(404)
        )

    mock(client, handle)
    response = client.post(HUB + "download", json={**REQUEST, "install_to_agent_id": "codex"})
    assert response.status_code == 201 and response.json()["partial_fallback"]
    assert Path(response.json()["installed"]["installed_path"]).joinpath("SKILL.md").read_bytes() == DOC
    assert client.post(HUB + "download", json={**REQUEST, "source": "demo/other"}).status_code == 409


@pytest.mark.parametrize("case", ["count", "size", "total", "depth", "escape", "host"])
async def test_quotas_and_upstream_paths(case):
    def handle(req):
        if case == "total":
            if req.url.host == "raw.githubusercontent.com":
                return httpx.Response(200, content=b"x" * MAX_FILE)
            rows = [
                {
                    "name": str(i),
                    "type": "file",
                    "download_url": f"https://raw.githubusercontent.com/demo/skills/main/{i}",
                }
                for i in range(10)
            ]
        elif case == "count":
            rows = [file(str(i)) for i in range(50)]
        elif case == "size":
            rows = [file("big", b"x" * (MAX_FILE + 1))]
        elif case == "depth":
            rows = [{"name": "dir", "type": "dir"}]
        elif case == "escape":
            rows = [file("../elsewhere")]
        else:
            rows = [{"type": "file", "name": "x", "download_url": "https://example.com/file"}]
        return httpx.Response(200, json=[file("SKILL.md"), *rows])

    with pytest.raises(HostingError) as exc:
        await SkillsHub(httpx.MockTransport(handle)).download(SOURCE, "pdf")
    assert exc.value.code == (
        "INVALID_SKILL_PATH" if case in ("host", "escape") else "SKILL_ARCHIVE_TOO_LARGE"
    )


@pytest.mark.parametrize(
    "path", ["../escape", "a/../../b", "/etc/passwd", ".git/config", "x//y", "x\\z", "a/./b", "x\n"]
)
def test_no_traversal(client, path):
    mock(client, lambda req: pytest.fail("unexpected network"))
    for field in ("skill_id", "source", "subdir"):
        res = client.post(HUB + "download", json={**REQUEST, field: path})
        assert res.status_code == 422 and res.json()["code"] == "INVALID_SKILL_PATH"


@pytest.mark.parametrize(
    ("agent", "directory"),
    [
        ("agy", ".agents"),
        ("codex", ".codex"),
        ("claude-code", ".claude"),
        ("claude", ".claude"),
        ("cursor", ".cursor"),
        ("openclaw", ".openclaw"),
        ("opencode", ".config/opencode"),
        ("hermes", ".hermes"),
        ("qoder", ".agents"),
    ],
)
def test_inventory_and_install(client, tmp_path, agent, directory):
    path = "/api/agents/" + agent + "/skills"
    home = tmp_path / "targets"
    root = home / directory / "skills"
    external = root / "outside"
    external.mkdir(parents=True)
    (external / "SKILL.md").write_text("Custom description")
    (root / "other").mkdir()

    def handle(req):
        if req.url.host == "skills.sh":
            return httpx.Response(200, json=CATALOG)
        return httpx.Response(200, json=[file("SKILL.md", body)])

    body = DOC
    mock(client, handle)
    assert client.post(HUB + "download", json=REQUEST).is_success
    assert client.post(
        "/api/registry", json={"id": "inline", "kind": "skill", "instructions": "test"}
    ).is_success
    before = client.get(path).json()
    assert before["primary_dir"] == str(root)
    assert before["counts"] == {"installed": 0, "external": 1, "downloaded": 1, "not_installed": 1}
    assert client.get(path + "/outside/preview").json()["content"] == "Custom description"
    assert client.delete(path + "/other").json()["code"] == "NOT_A_SKILL_DIRECTORY"
    assert client.delete(path + "/outside").status_code == 409
    assert client.delete(path + "/outside?allow_external=true").is_success
    for uid in ("pdf", "inline"):
        assert (
            client.post(path + "/install", json={"skill_id": uid}).json()["item"]["status"]
            == "installed"
        )
    assert (
        client.get(HUB + "popular?agent_id=" + agent).json()["items"][0]["agent_status"] == "installed"
    )
    assert client.get(path + "/pdf/preview").json()["name"] == "PDF"
    body = DOC + b"\nRevision"
    assert client.post(HUB + "download", json=REQUEST).is_success
    assert client.get(path).json()["items"][1]["needs_update"]
    assert not client.post(path + "/install", json={"skill_id": "pdf"}).json()["item"]["needs_update"]
    if agent == "agy":
        assert client.get(SKILLS).json()["items"][1]["in_compat_dir"]
        assert client.delete(SKILLS + "/pdf?location=compat").json()["is_shared_dir"]
    else:
        assert client.delete(path + "/pdf").is_success
    assert client.get(path).json()["items"][1]["status"] == "downloaded"
    assert client.delete(HUB + "library/pdf").is_success
    assert client.get("/api/agents/mock/skills").json()["primary_dir"] == ""
    assert (
        client.post("/api/agents/mock/skills/install", json={"skill_id": "inline"}).status_code == 409
    )
    assert client.get("/api/agents/unknown/skills").status_code == 404


def test_links(client, tmp_path):
    root = tmp_path / "targets/.codex/skills"
    root.mkdir(parents=True)
    real = tmp_path / "outside"
    real.mkdir()
    (real / "SKILL.md").write_bytes(DOC)
    folder = root / "pdf"
    folder.symlink_to(real, target_is_directory=True)
    mock(client, lambda req: httpx.Response(200, json=[file("SKILL.md")]))
    assert client.post(HUB + "download", json=REQUEST).is_success
    assert client.post(SKILLS + "/install", json={"skill_id": "pdf"}).status_code == 422
    item = client.get(SKILLS).json()["items"][0]
    assert item["is_symlink"] and item["status"] == "external" and item["in_library"]
    assert not item["managed_by_twinforge"] and not item["needs_update"]
    assert item["files_count"] == 0 and item["name"] == "pdf"
    assert client.get(SKILLS + "/pdf/preview").status_code == 422
    refused = client.delete(SKILLS + "/pdf")
    assert refused.status_code == 409 and refused.json()["is_symlink"]
    assert refused.json()["code"] == "EXTERNAL_SKILL_CONFIRM_REQUIRED"
    assert folder.is_symlink()
    assert client.delete(SKILLS + "/pdf?allow_external=true").is_success
    assert not folder.exists() and (real / "SKILL.md").exists()
    library = tmp_path / "home/skills_library/pdf"
    (library / "link").symlink_to(real)
    assert client.post(SKILLS + "/install", json={"skill_id": "pdf"}).status_code == 422
    assert client.delete(HUB + "library/pdf").status_code == 422
    root.rmdir()
    root.symlink_to(real)
    assert client.delete(SKILLS + "/pdf?allow_external=true").status_code == 422
    assert (real / "SKILL.md").is_file()


def test_catalog_status_is_not_cached(client):
    def handle(req):
        if req.url.host == "skills.sh":
            return httpx.Response(200, json=CATALOG)
        return httpx.Response(200, json=[file("SKILL.md")])

    mock(client, handle)
    path = HUB + "search?q=pdf&agent_id=codex"
    assert client.get(path).json()["items"][0]["agent_status"] == "not_installed"
    assert client.post(SKILLS + "/install", json={**REQUEST, "from": "skills_sh"}).is_success
    assert client.get(path).json()["items"][0]["agent_status"] == "installed"
    assert client.get(path.replace("codex", "agy")).json()["items"][0]["agent_status"] == "downloaded"
    assert client.get(path).json()["cached"]
    assert "agent_status" not in client.get(HUB + "search?q=pdf").json()["items"][0]


def test_install_isolation_and_primary_precedence(client, tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "ignored"))
    for directory in (".agents", ".codex", ".gemini/antigravity"):
        root = tmp_path / "targets" / directory / "skills/pdf"
        root.mkdir(parents=True)
        (root / "SKILL.md").write_bytes(DOC)
    assert not client.get(SKILLS).json()["items"][0]["in_compat_dir"]
    assert client.delete(SKILLS + "/pdf?allow_external=true").is_success
    assert client.get(SKILLS).json()["items"][0]["in_compat_dir"]
    assert client.delete(SKILLS + "/pdf?location=compat&allow_external=true").is_success
    assert client.get("/api/agents/agy/skills").json()["items"][0]["in_compat_dir"]
    assert not (tmp_path / "ignored").exists()


async def test_query_lru_and_redirect_guard():
    def handle(req):
        if req.url.params.get("q") == "redirect":
            return httpx.Response(302, headers={"Location": "https://example.com/"})
        return httpx.Response(200, json=CATALOG)

    hub = SkillsHub(httpx.MockTransport(handle))
    for index in range(65):
        await hub.search("query" + str(index))
    assert len(hub.cache) == 64 and not (await hub.search("query0"))["cached"]
    with pytest.raises(HostingError) as exc:
        await hub.search("redirect")
    assert exc.value.code == "SKILLS_HUB_UNAVAILABLE"


def test_shared_dangling_link_with_registered_name(client, tmp_path):
    root = tmp_path / "targets/.agents/skills"
    root.mkdir(parents=True)
    link = root / "sample"
    link.symlink_to(tmp_path / "missing")
    assert client.post(
        "/api/registry", json={"id": "sample", "kind": "skill", "instructions": "demo"}
    ).is_success
    data = client.get(SKILLS).json()
    assert data["counts"]["external"] == 1 and data["counts"]["installed"] == 0
    row = data["items"][0]
    assert row["status"] == "external" and row["is_symlink"] and row["in_compat_dir"]
    assert not row["managed_by_twinforge"] and not row["needs_update"]
    assert client.delete(SKILLS + "/sample").status_code == 409
    assert link.is_symlink()
    assert client.delete(SKILLS + "/sample?location=compat&allow_external=true").is_success
    assert not link.is_symlink() and not (tmp_path / "missing").exists()
    assert client.get(SKILLS).json()["items"][0]["status"] == "not_installed"
