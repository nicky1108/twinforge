import secrets
import tomllib

import pytest
import yaml
from pydantic import ValidationError
from twinforge.config import Settings, Workspace, resolve, sample_graph
from twinforge.context import PREDICATES, ContextEngine
from twinforge.knowledge import ONLINE, KnowledgeIndex, KnowledgeSource
from twinforge.registry import Entry, ProjectionCompiler, Registry


def test_workspace_defaults_refs_and_salt(monkeypatch):
    s = Settings()
    assert s.load().vault_path == sample_graph()
    s.save(Workspace(workspace_id="second"))
    assert s.load("second").workspace_id == "second"
    with pytest.raises(ValidationError):
        s.load("../other")
    assert Settings().salt == s.salt
    ref = "${TEST_LOCAL_SALT}"
    monkeypatch.setenv("TEST_LOCAL_SALT", secrets.token_hex())
    (s.home / "config.yaml").write_text(yaml.safe_dump({"hash_salt_ref": ref}))
    assert Settings().salt == resolve(ref) != s.salt
    for file in s.home.rglob("*.yaml"):
        assert resolve(ref) not in file.read_text()
    with pytest.raises(ValidationError):
        Workspace.model_validate({"dingtalk": {"access_token_ref": resolve(ref)}})


def test_rebuild_search_and_neighbors(tmp_path):
    engine = ContextEngine(tmp_path / "context.db", sample_graph())
    stats = engine.rebuild_index()
    graph = engine.graph()
    assert stats["entities"] >= 12 and not stats["warnings"]
    assert {n["predicate"] for n in graph["relationships"]} == set(PREDICATES)
    assert engine.search("星桥")[0]["id"] == "projects/bridge"
    assert engine.search("星桥", "阿林")[0]["name"] == "小林"
    assert any(n["id"] == "people/lin" for n in engine.neighbors("people/owner"))
    assert engine.search(' " * ? ') == []
    assert engine.rebuild_index() == stats
    assert engine.graph() == graph
    for length in (0, 1, 64, 800, 4000):
        ctx = engine.assemble_context("星桥", "阿林", length)
        assert len(ctx["text"].encode()) == ctx["tokens"] <= length
    assert "style" in [b["id"] for b in ctx["blocks"]]
    assert "小舟" in ctx["text"]
    assert "小舟" not in engine.assemble_context("星桥", "小舟", zone="external")["text"]


def test_nonconforming_edge_and_alias_target(tmp_path):
    p = tmp_path / "people"
    p.mkdir()
    (p / "a.md").write_text("""---
name: 甲
id: alpha
graph:
  relationships:
    - {predicate: 错误, object: "[[乙]]"}
    - {predicate: 同事, object: "[[people/b.md|乙]]", as_of: 2026-01-01, evidence: 示例, status: inferred, confidence: high, verification: chat_backed}
---
甲的档案""")
    (p / "b.md").write_text("---\nid: beta\nname: 乙\n---\n测试文档")
    engine = ContextEngine(tmp_path / "ctx.db", tmp_path)
    assert engine.rebuild_index() == {"entities": 2, "relationships": 1, "warnings": ["people/a.md"]}
    assert engine.neighbors("alpha")[0]["object_id"] == "beta"
    (p / "a.md").unlink()
    assert engine.rebuild_index()["relationships"] == 0


def test_knowledge_hash_chunks_and_tombstone(tmp_path):
    root = tmp_path / "docs"
    root.mkdir()
    doc = root / "guide.md"
    doc.write_text("# 上手\n" + "资料" * 520 + "增量挂载")
    (root / "invalid.py").write_bytes(b"\0bad")
    (root / ".gitignore").write_text("ignore.txt")
    (root / "ignore.txt").write_text("不可读")
    (root / "external.md").symlink_to(doc)
    index = KnowledgeIndex(tmp_path / "kb.db")
    uid = index.register(KnowledgeSource(path=str(root)))
    assert index.sync(uid)["changed"] == 1
    hit = index.search("增量挂载")[0]
    assert hit["position"] > 0 and hit["section_path"] == "上手"
    assert hit["doc_uri"] == str(doc) and hit["snippet"] in doc.read_text()
    assert not index.search("不可读")
    assert index.sync(uid)["skipped"] == 1
    doc.write_text("完全替换")
    assert index.sync(uid)["changed"] == 1
    assert index.search("完全替换")
    assert not index.search("增量挂载")
    doc.unlink()
    assert index.sync(uid)["deleted"] == 1
    assert not index.rows("SELECT * FROM chunks_fts")
    assert set(ONLINE) == {"dingtalk_doc", "feishu_doc", "web_page", "note"}
    assert all(not a.health_check()["available"] for a in ONLINE.values())


@pytest.mark.parametrize(
    "zone,count",
    [("external", 1), ("internal_group", 2), ("internal_dm", 2), ("owner_self", 3), ("invalid", 1)],
)
def test_knowledge_sql_acl(zone, count, tmp_path):
    index = KnowledgeIndex(tmp_path / "kb.db")
    for scope in ("owner_only", "external_safe", "workspace_internal"):
        file = tmp_path / (scope + ".ts")
        file.write_text("const term = '双字搜索'")
        uid = index.register(KnowledgeSource(path=str(file), disclosure_scope=scope))
        index.sync(uid)
    assert len(index.search("双字搜索", zone)) == count
    assert len(index.search("搜索", zone)) == count
    index.remove(uid)
    assert len(index.search("双字搜索")) == 2


def test_projection_and_registry(tmp_path, monkeypatch):
    secret = secrets.token_hex()
    monkeypatch.setenv("TEST_MCP", secret)
    registry = Registry(tmp_path, tmp_path / "one")
    other = Registry(tmp_path, tmp_path / "two")
    mcp = Entry(
        id="local",
        kind="mcp",
        scope="global",
        command="uvx",
        args=["read-only"],
        env_refs={"AUTH": "${TEST_MCP}"},
    )
    skill = Entry(id="writer", kind="skill", description="简短", instructions="先给结论")
    registry.put(mcp, create=True)
    registry.put(skill, create=True)
    assert registry.get("local", "global") == mcp
    assert other.list() == [mcp]
    compiler = ProjectionCompiler()
    for target in ("agy", "claude-code", "codex", "opencode", "qoder", "hermes", "codebuddy", "dsh"):
        output = compiler.compile(target, registry.list())["files"]
        assert "先给结论" in str(output) and "${TEST_MCP}" in str(output)
        assert secret not in str(output)
        if target == "codex":
            assert tomllib.loads(output["config.toml"])["mcp_servers"]["local"]["command"] == "uvx"
    mcp.enabled = False
    registry.put(mcp)
    assert "uvx" not in str(compiler.compile("agy", registry.list()))
    registry.remove("writer", "workspace")
    assert len(registry.list()) == 1
    for file in tmp_path.rglob("entries.yaml"):
        assert secret not in file.read_text()
    with pytest.raises(ValidationError):
        Entry(id="bad", kind="mcp", command="run", env_refs={"AUTH": secret})


def test_malformed_scope_never_leaks(tmp_path):
    docs = tmp_path / "knowledge"
    docs.mkdir()
    (docs / "note.md").write_text('---\ndisclosure_scope: ""\n---\n内部材料')
    graph = ContextEngine(tmp_path / "index.db", tmp_path)
    assert graph.rebuild_index()["warnings"] == ["knowledge/note.md"]
    assert not graph.search("材料", zone="external")
    assert not graph.search("材料", zone="internal_dm")
    assert graph.search("材料", zone="owner_self")


def test_knowledge_redacts_credentials(tmp_path):
    doc = tmp_path / "guide.txt"
    value = secrets.token_urlsafe()
    doc.write_text("搜索测试 Bearer " + value)
    kb = KnowledgeIndex(tmp_path / "index.db")
    kb.sync(kb.register(KnowledgeSource(path=str(doc))))
    hits = kb.search("搜索")
    assert hits and value not in str(hits)
    assert value.encode() not in kb.path.read_bytes()
