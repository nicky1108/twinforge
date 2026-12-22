import json
from collections import Counter
from itertools import combinations
from unittest.mock import Mock

import pytest
from twinforge.config import Settings
from twinforge.context import ContextEngine
from twinforge.context.external_sources import load_sources
from twinforge.context.sections import normalized_date

URL = "/api/context/workbench"


def test_sample_workbench(client):
    graph = client.get("/api/context/graph").json()
    board = client.get(URL).raise_for_status().json()
    assert board["entity_stats"] == Counter(e["type"] for e in graph["entities"])
    assert [c["key"] for c in board["habits"]] == ["expression", "pace", "decision", "focus"]
    assert all(c["title"] and c["text"] and "尚未" not in c["text"] for c in board["habits"])
    people = board["people"]
    assert people["owner"]["id"] == "people/owner"
    assert {p["role_group"]: p["color"] for p in people["nodes"]} == {
        "superior": "#E8B84A",
        "subordinate": "#8B6CF7",
        "customer": "#4C8DFF",
        "peer": "#2FBE8F",
    }
    ids = {p["id"] for p in people["nodes"]}
    assert people["edges"]
    for edge in people["edges"]:
        assert {edge["subject_id"], edge["object_id"]} <= ids
    for node in people["nodes"]:
        assert node["initial"] == node["name"][0]
        assert node["role_label"] and node["summary"] and node["title"]
        assert node["body"] and node["rel_path"] and node["relations"]
        for edge in node["relations"]:
            assert edge["evidence"] and edge["predicate"]
            assert {node["id"], edge["id"]} == {edge["subject_id"], edge["object_id"]}

    projects = board["projects"]
    assert projects["owner"] == people["owner"]
    assert projects["items"] and projects["customers"]
    shared = []
    for key, kind in (("items", "project"), ("customers", "customer")):
        for page in projects[key]:
            assert page["kind"] == kind
            assert page["summary"] and page["status"] and page["body"] and page["rel_path"]
            assert all(page[b] for b in ("milestones", "decisions", "risks", "tasks", "participants"))
            members = {p["id"] for p in page["participants"]}
            assert members <= ids | {people["owner"]["id"]}
            shared.append(members)
    assert any(len(a & b) >= 2 for a, b in combinations(shared, 2))

    ledger = board["ledger"]
    names = {e["id"]: e["name"] for e in graph["entities"]}
    for key in ("todo", "watch", "done"):
        assert ledger[key]
        for row in ledger[key]:
            assert names[row["entity_id"]] == row["entity_name"]
            assert row["id"] and row["tag"] and row["summary"] and row["title"]
            assert row["updated_at"] and row["updated_at"] <= ledger["updated_at"]
    assert not client.post("/api/context/rebuild").json()["warnings"]
    assert client.get(URL).json() == board
    assert client.get("/api/context/graph").json() == graph


def test_workbench_empty_isolated_and_rebuilt(client, tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    client.post(
        "/api/workspaces",
        json={"workspace_id": "empty", "display_name": "空白", "vault_path": str(vault)},
    ).raise_for_status()
    args = {"workspace": "empty"}
    empty = client.get(URL, params=args).json()
    assert empty["entity_stats"] == {}
    assert len(empty["habits"]) == 4
    assert not empty["people"]["nodes"] and not empty["people"]["edges"]
    assert not empty["projects"]["customers"] and not empty["projects"]["items"]
    assert empty["ledger"] == {"updated_at": "", "todo": [], "watch": [], "done": []}
    (vault / "projects").mkdir()
    (vault / "profile").mkdir()
    (vault / "profile/style.md").write_text("用列表说明。")
    path = vault / "projects/test.md"
    path.write_text("""---
name: 样例项目
updated: 2026-09-12
---
## 事项
- [ ] 制作样本 | 准备两组材料
- [x] 2026-09-10 收集意见
## 里程碑
- 试用版上线
## 风险
- 材料可能不足
""")
    assert client.get(URL, params=args).json() == empty
    client.post("/api/context/rebuild", params=args).raise_for_status()
    board = client.get(URL, params=args).json()
    assert board["habits"][0]["text"] == "用列表说明。"
    assert board["projects"]["items"][0]["name"] == "样例项目"
    assert board["projects"]["items"][0]["participants"] == []
    ledger = board["ledger"]
    assert ledger["updated_at"] == "2026-09-12"
    assert ledger["todo"][0]["title"] == "制作样本"
    assert ledger["todo"][0]["summary"] == "准备两组材料"
    assert ledger["done"][0]["updated_at"] == "2026-09-10"
    assert {item["title"] for item in ledger["watch"]} == {"试用版上线", "材料可能不足"}
    assert "样例项目" not in client.get(URL).text
    path.unlink()
    client.post("/api/context/rebuild", params=args).raise_for_status()
    assert client.get(URL, params=args).json()["ledger"] == empty["ledger"]


def test_custom_owner_reverse_edge_and_task(tmp_path):
    people = tmp_path / "people"
    people.mkdir()
    (people / "owner.md").write_text("---\nid: self\n---\n## 决策偏好\n先验证")
    (people / "other.md").write_text("""---
graph:
  relationships:
  - predicate: 上级
    object: self
    evidence: 虚构的汇报关系
    confidence: high
    status: confirmed
    verification: user_confirmed
    as_of: 2026-06-01
---
职位：编辑
""")
    (tmp_path / "knowledge").mkdir()
    (tmp_path / "knowledge/task.md").write_text(
        "---\ntype: task\nname: 校对\nstatus: done\n---\n通读样稿"
    )
    engine = ContextEngine(tmp_path / "ctx.db", tmp_path)
    assert not engine.rebuild_index()["warnings"]
    board = engine.workbench()
    assert board["people"]["owner"]["id"] == "self"
    assert board["people"]["nodes"][0]["role_group"] == "subordinate"
    assert board["habits"][2]["text"] == "先验证"
    assert board["ledger"]["done"][0]["title"] == "校对"


def test_profile_ledger_wikilink_and_fenced_examples(tmp_path):
    (tmp_path / "people").mkdir()
    (tmp_path / "people/owner.md").write_text("---\nupdated: 2026-12-01\n---\n## 要点\n示例负责人")
    (tmp_path / "profile").mkdir()
    (tmp_path / "profile/ledger.md").write_text("""## 待办
- [ ] 2026-12-02 核对[[projects/demo|演示项目]]｜复查两次记录
~~~markdown
- [x] 排除代码示例
~~~
## 近期事件
- 回访记录更新
""")
    graph = ContextEngine(tmp_path / "graph.db", tmp_path)
    graph.rebuild_index()
    ledger = graph.workbench()["ledger"]
    assert ledger["updated_at"] == "2026-12-02"
    assert ledger["todo"][0]["title"] == "核对演示项目"
    assert ledger["todo"][0]["summary"] == "复查两次记录"
    assert ledger["watch"][0]["entity_id"] == "people/owner"
    assert ledger["watch"][0]["updated_at"] == "2026-12-01"
    assert not ledger["done"]


CONFIG = "/api/graph/config"


def update(client, **fields):
    return client.put(CONFIG, json=fields).raise_for_status().json()


def test_owner_declarations_priority_unique_and_unmatched(client, tmp_path):
    vault = tmp_path / "vault"
    people = vault / "people"
    people.mkdir(parents=True)
    (people / "p1.md").write_text(
        "---\nid: people/one\nname: 样例甲\naliases: [共用, First]\n---\n## 表达方式\n不说套话"
    )
    (people / "样例乙.md").write_text("---\nid: two\naliases: [共用]\n---\n")
    (people / "owner.md").write_text("---\nid: default\n---\n")
    (vault / "index.md").write_text("- **中心人物：** [[people/样例乙|本人]]")
    (vault / "FORMAT.md").write_text("中心页为 `[[First]]`")
    update(client, vault_path=str(vault))

    def check(method, uid):
        board = client.get(URL).raise_for_status().json()
        assert board["owner_resolution"]["method"] == method
        assert board["people"]["owner"]["id"] == board["owner_resolution"]["owner_id"] == uid
        assert len(board["people"]["nodes"]) + bool(uid) == len(list(people.iterdir()))
        assert sum(board["entity_stats"].values()) == len(list(people.iterdir()))

    check("index_md", "two")
    for ref in ("people/one", "people/p1.md", "first", "样例甲"):
        update(client, owner_entity_id=ref)
        check("config", "people/one")
    update(client, owner_entity_id="共用")
    check("index_md", "two")
    (vault / "index.md").write_text("---\ncenter_entity: [[people/p1]]\n---\nOwner: two")
    client.post("/api/context/rebuild").raise_for_status()
    check("index_md", "people/one")
    (vault / "index.md").unlink()
    (vault / "index.md").symlink_to(people / "owner.md")
    client.post("/api/context/rebuild").raise_for_status()
    check("format_md", "people/one")
    (vault / "FORMAT.md").write_text("中心页：[[people/样例乙]]" + "x" * 262145)
    client.post("/api/context/rebuild").raise_for_status()
    check("people_owner", "default")
    (people / "owner.md").unlink()
    for marker in ["is_owner: true", "role: owner", "type: owner", "aliases: [Self]"]:
        (people / "focus.md").write_text(f"---\n{marker}\n---\n")
        client.post("/api/context/rebuild").raise_for_status()
        check("alias", "people/focus")
    (people / "focus.md").unlink()
    client.post("/api/context/rebuild").raise_for_status()
    check("unmatched", "")


@pytest.mark.parametrize("source,method", [("index.md", "index_md"), ("FORMAT.md", "format_md")])
def test_owner_declaration_precedence_over_prose(tmp_path, source, method):
    vault = tmp_path / "vault"
    people = vault / "people"
    people.mkdir(parents=True)
    for name in ("plain", "linked", "explicit"):
        (people / f"{name}.md").write_text(f"# {name}")
    engine = ContextEngine(tmp_path / "context.db", vault)
    prose = "本人页是所有关系的锚点。\n本人为文档维护者。\n"
    plain = "Owner: people/plain\n"
    linked = "- **中心人物：** [[people/linked|主角]]"
    for body, expected in [
        (prose, ""),
        (prose + plain, "plain"),
        (prose + plain + linked, "linked"),
        (prose + "中心页为 `[[people/linked]]`", "linked"),
        ("---\nowner: people/explicit\n---\n" + prose + linked, "explicit"),
    ]:
        (vault / source).write_text(body)
        engine.rebuild_index()
        owner = engine.workbench()["owner_resolution"]
        assert owner["method"] == (method if expected else "unmatched")
        assert owner["owner_id"] == (f"people/{expected}" if expected else "")


def test_profile_real_style_page_and_external_precedence(client, tmp_path):
    vault = tmp_path / "vault"
    for folder in ["people", "knowledge"]:
        (vault / folder).mkdir(parents=True)
    (vault / "index.md").write_text("中心人物：[[people/alpha]]")
    owner = vault / "people/alpha.md"
    owner.write_text("## 要点\n往来记录")
    manual = vault / "knowledge/称呼与语气手册.md"
    manual.write_text(
        "# 手册\n## 要点\n- 2026-06-01 · 最近查看过这份样例文档\n## 相关\n- [[people/alpha]]"
    )
    habits, style = tmp_path / "habits.json", tmp_path / "memory.json"
    habits.write_text(
        json.dumps(
            {
                "updated_at": "2026-11-08",
                "items": [
                    {"key": "expression", "text": "先说大意。"},
                    {"title": "工作节奏", "summary": "上午集中处理"},
                    {"key": "decision", "description": "小步试验"},
                    {"key": "priority", "content": "演示材料"},
                ],
            }
        )
    )
    style.write_text(
        json.dumps(
            {
                "notes": [
                    {"rating": "prefer", "comment": "先答问题。"},
                    {"rating": "avoid", "comment": "大段罗列"},
                    {"enabled": False, "comment": "无效项"},
                    {"archived": True, "comment": "归档项"},
                ]
            }
        )
    )

    def snapshot():
        return [(p.stat().st_mtime_ns, p.read_bytes()) for p in (habits, style)]

    before = snapshot()
    config = update(
        client,
        vault_path=str(vault),
        readonly_habits_file="~/habits.json",
        readonly_style_file=str(style),
    )
    assert config["external_sources_status"]["readonly_style_file"]["status"] == "ok"
    assert Settings().load().graph_context.readonly_habits_file == habits
    board = client.get(URL).raise_for_status().json()
    assert [c["text"] for c in board["habits"][1:]] == ["上午集中处理", "小步试验", "演示材料"]
    card = board["habits"][0]
    assert not card["is_empty"] and "先说大意" in card["full_text"] and "先答问题" in card["full_text"]
    assert board["style_profile"]["summary"] == "先答问题。\n避免：大段罗列\n先说大意。"
    assert board["style_profile"]["updated_at"] == "2026-11-08"

    def rebuild():
        client.post("/api/context/rebuild").raise_for_status()
        return client.get(URL).raise_for_status().json()["habits"][0]

    manual.write_text("# 手册\n## 要点\n按话题直接回答，省去开场寒暄。\n## 相关\n- [[不应出现在正文]]")
    assert rebuild()["text"] == "按话题直接回答，省去开场寒暄。"
    owner.write_text("沟通风格：先说结论\n## 响应节奏\n优先答疑")
    assert rebuild()["text"] == "先说结论"
    (vault / "profile").mkdir()
    (vault / "profile/style.md").write_text("## 回复风格\n先答问题。\n" + "合成偏好" * 160)
    card = rebuild()
    assert len(card["text"]) == 120 and len(card["full_text"]) == 600
    assert card["source"] == "profile" and card["full_text"].startswith("先答问题")
    assert snapshot() == before
    style.unlink()
    habits.write_text("{damaged")
    board = client.get(URL).raise_for_status().json()
    warnings = [s for s in board["style_profile"]["sources"] if s["warning"]]
    assert len(warnings) == 2 and str(tmp_path) not in str(warnings)
    assert all(s["status"] == "unavailable" for s in warnings)
    assert client.get(CONFIG).json()["external_sources_status"]["readonly_style_file"]["warning"]
    assert update(client, readonly_style_file="")["graph_context"]["readonly_style_file"] is None


def test_file_validation_is_atomic_and_private(client, tmp_path, monkeypatch):
    good = tmp_path / "sample.md"
    good.write_text("先回复问题")
    (tmp_path / "link.md").symlink_to(good)
    (tmp_path / "folder").symlink_to(tmp_path)
    (tmp_path / "big.txt").write_bytes(b"x" * (2 * 1024 * 1024 + 1))
    (tmp_path / "dir.json").mkdir()
    monkeypatch.setenv("TEST_TOKEN", "sample-credential")
    for path in [
        "relative.md",
        "~/../outside.md",
        "/etc/passwd",
        "/etc/demo.txt",
        "~/.ssh/id_rsa",
        "~/.aws/demo.json",
        "~/.twinforge/x.md",
        "~/home/demo.md",
        "~/src.py",
        "~/x.db",
        "~/link.md",
        "~/folder/sample.md",
        "~/dir.json",
        "~/token=demo.txt",
        "~/sample-credential.md",
        "~/new\nfile.md",
        "~/bad\0.md",
        "~/big.txt",
        "~/gone.md",
    ]:
        res = client.put(CONFIG, json={"readonly_ledger_file": path, "owner_entity_id": "test"})
        assert res.status_code == 400
        expected = {"~/big.txt": "EXTERNAL_FILE_TOO_LARGE", "~/gone.md": "EXTERNAL_FILE_NOT_FOUND"}
        assert res.json()["code"] == expected.get(path, "INVALID_EXTERNAL_FILE_PATH")
        assert path not in res.text and str(tmp_path) not in res.text
    assert Settings().load().graph_context.owner_entity_id == ""
    update(client, readonly_style_file=str(good))
    good.unlink()
    good.symlink_to(tmp_path / "big.txt")
    status = client.get(CONFIG).json()["external_sources_status"]["readonly_style_file"]
    assert status["status"] == "unavailable"


@pytest.mark.parametrize("kind", ["style", "habits", "ledger"])
def test_external_sources_reject_agent_files_before_decoding(client, tmp_path, monkeypatch, kind):
    key = f"readonly_{kind}_file"
    settings = Settings()
    config = settings.load().graph_context

    parser = Mock()
    monkeypatch.setattr("twinforge.context.external_sources._parse", parser)
    for name in [
        ".gemini/config/demo.json",
        ".codex/notes.md",
        ".gemini/config/mcp_config.json",
        ".gemini/antigravity-cli/mcp_oauth_tokens.json",
        "data/ec_secrets.json",
        "data/mcp_config.json",
        "data/mcp_oauth_tokens.json",
        "data/MCP_CONFIG.JSON",
        ".GEMINI/demo.txt",
    ]:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}")
        res = client.put(CONFIG, json={key: "~/" + name})
        assert res.status_code == 400 and res.json()["code"] == "INVALID_EXTERNAL_FILE_PATH"
        assert name not in res.text
        # Previously saved settings and manual YAML edits must be rechecked at read time.
        edited = config.model_copy(update={key: path})
        assert load_sources(edited, settings.home)[kind].status == "unavailable"
    alias = tmp_path / "alias.json"
    alias.hardlink_to(tmp_path / ".gemini/config/mcp_config.json")
    assert client.put(CONFIG, json={key: str(alias)}).status_code == 400
    parser.assert_not_called()
    assert getattr(settings.load().graph_context, key) is None


def test_external_dates_accept_seconds_and_milliseconds_but_not_booleans():
    for timestamp in [1767225600, 1767225600000, "1767225600", "1767225600000"]:
        assert normalized_date(timestamp) == "2026-01-01"
    assert normalized_date(True) == normalized_date(False) == ""


def test_knowledge_explicit_and_legacy_ledger(client, tmp_path):
    vault = tmp_path / "vault"
    docs = vault / "knowledge"
    docs.mkdir(parents=True)
    (vault / "profile").mkdir()
    (vault / "profile/ledger.md").write_text("- [ ] 无中心人物的档案事项")
    (docs / "meeting.md").write_text("""---
type: knowledge
kind: meeting
updated: 2026-01-12
---
## 要点
- 普通记录
- [ ] 核对清单
- [x] 已看样稿
## 行动项
- 同步材料
- 核对工资信息
## Action Items
- 复印样稿
## 风险与阻塞
- 缺少样稿
## 关键决策
- 采用简版
## 相关
- [[普通记录]]
""")
    (docs / "empty.md").write_text("## 摘要\n- 明天前请确认材料\n## 要点\n- 普通记录")
    file = tmp_path / "ledger.json"
    file.write_text(
        json.dumps(
            {
                "updated_at": "2026-10-10T13:30:15",
                "items": [
                    {"bucket": "todo", "title": "核对 清单！", "updated_at": "2026-08-01"},
                    {
                        "bucket": "pending",
                        "title": "归档材料",
                        "tags": ["新任务"],
                        "summary": "token=unit_test",
                        "source_label": "本机清单",
                    },
                    {"bucket": "risk", "title": "物料不足"},
                    {"bucket": "closed", "title": "试印成功", "updated_at": 1767225600000},
                    {"bucket": "done", "title": "样例敏感", "summary": "绩效等级"},
                    {"bucket": "watch", "title": "激励规则"},
                    {"bucket": "unknown", "title": "丢弃"},
                ],
            }
        )
    )
    before = file.stat().st_mtime_ns, file.read_bytes()
    update(client, vault_path=str(vault), readonly_ledger_file=str(file))
    ledger = client.get(URL).raise_for_status().json()["ledger"]
    assert set(ledger) == {"todo", "watch", "done", "updated_at"}
    assert ledger["updated_at"] == "2026-10-10"
    assert {i["title"] for i in ledger["todo"]} == {
        "核对清单",
        "同步材料",
        "复印样稿",
        "归档材料",
        "无中心人物的档案事项",
    }
    assert {i["title"] for i in ledger["done"]} == {"已看样稿", "试印成功"}
    assert {i["title"] for i in ledger["watch"]} == {"缺少样稿", "物料不足", "采用简版"}
    row = ledger["todo"][0]
    assert not row["clickable"] and row["source"] == "external_ledger" and not row["entity_id"]
    assert row["tag"] == "新任务" and row["summary"] == "[已脱敏]" and row["entity_name"] == "本机清单"
    assert ledger["done"][-1]["updated_at"] == "2026-01-01"
    assert before == (file.stat().st_mtime_ns, file.read_bytes())
    file.write_text(json.dumps({"todo": ["条目"], "watch": [{"title": "新风险"}], "done": []}))
    assert "新风险" in client.get(URL).text
    file.write_text("{")
    assert client.get(URL).json()["ledger_meta"]["sources"][-1]["status"] == "unavailable"


def test_markdown_variants_buckets_limit_and_metadata(client, tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    (tmp_path / "habits.MD").write_text("## 判断原则\n先做验证\n## 时间安排\n下午开会")
    (tmp_path / "style.txt").write_text("简洁作答")
    (tmp_path / "ledger.markdown").write_text(
        "- [x] 样例完成\n## 待办\n" + "\n".join(f"- 2026-01-{i:02} 任务{i}" for i in range(1, 18))
    )
    update(
        client,
        vault_path=str(vault),
        readonly_habits_file="~/habits.MD",
        readonly_style_file="~/style.txt",
        readonly_ledger_file="~/ledger.markdown",
        ledger_max_items_per_bucket=10,
    )
    board = client.get(URL).raise_for_status().json()
    assert [x["text"] for x in board["habits"][:3]] == ["简洁作答", "下午开会", "先做验证"]
    assert board["ledger_meta"]["truncated"] and board["ledger_meta"]["total_before_limit"] == 18
    assert board["ledger"]["done"][0]["title"] == "样例完成"
    assert len(board["ledger"]["todo"]) == 10 and board["ledger"]["todo"][0]["title"] == "任务17"
    for n in [9, 201]:
        assert client.put(CONFIG, json={"ledger_max_items_per_bucket": n}).status_code == 422


async def test_recent_message_extraction_and_privacy(runtime, tmp_path):
    from twinforge.api import GraphConfigUpdate
    from twinforge.connectors.base import ContentBlock

    r = runtime
    vault = tmp_path / "vault"
    (vault / "projects").mkdir(parents=True)
    (vault / "projects/demo.md").write_text("- [ ] 麻烦确认演示安排")
    file = tmp_path / "ledger.json"
    file.write_text(json.dumps({"todo": ["请确认试印时间"], "watch": ["样稿存在延期风险"]}))
    await r.update_graph_config(
        GraphConfigUpdate(vault_path=str(vault), readonly_ledger_file=str(file))
    )
    for text in [
        "麻烦确认演示安排",
        "请确认试印时间。第一批",
        "请确认试印时间。第二批",
        "样稿存在延期风险",
        "样稿已经搞定了",
        "好的",
        "帮忙看看调薪幅度",
        "还没搞定这批样稿",
        "请确认密码：无需保存",
        "[引用] 请确认邮件里的旧事项",
        "[AI分身代回] 请确认转发信息",
    ]:
        await r.ingest_event(r.simulator.make(text))
    for fields in (
        {"is_bot": True},
        {"is_mention_all": True},
        {"conversation_type": "group", "is_mention_owner": False},
    ):
        await r.ingest_event(r.simulator.make("请确认无关材料").model_copy(update=fields))
    quote = r.simulator.make("收到")
    quote.blocks.append(ContentBlock(kind="forward", text="[转发] 请确认转发的事项"))
    await r.ingest_event(quote)
    r.ws.orchestration.blocked_sender_hashes = [r.audit.hash("bad")]
    await r.ingest_event(r.simulator.make("请确认拦截消息", sender_id="bad"))
    await r.rebuild_graph()
    signals = r.graph.list_ledger_signals()
    assert len(signals) == 4
    repeat = next(row for row in signals if row["occurrences"] == 2)
    assert repeat["summary"].endswith("第二批")
    board = r.workbench()
    ledger = board["ledger"]
    assert [row["source"] for row in ledger["todo"]] == ["recent_messages", "vault"]
    assert [row["source"] for row in ledger["watch"]] == ["recent_messages"]
    assert ledger["done"][0]["title"] == "样稿已经搞定了"
    assert r.graph.path.stat().st_mode & 0o777 == 0o600
    for row in r.audit.recent()["events"]:
        assert row["preview_text"].endswith(" 字")
    for path in r.folder.glob("audit*"):
        assert "试印时间".encode() not in path.read_bytes()
    assert "调薪".encode() not in r.graph.path.read_bytes()
    await r.update_graph_config(GraphConfigUpdate(extract_ledger_from_messages=False))
    await r.ingest_event(r.simulator.make("请确认第二次印刷数量"))
    assert r.graph.list_ledger_signals() == signals
    assert not any(i["source"] == "recent_messages" for i in r.workbench()["ledger"]["todo"])


async def test_retention_and_legacy_preview_readonly(runtime, tmp_path):
    from twinforge.api import GraphConfigUpdate
    from twinforge.context.ledger_extractor import RETENTION_MS, extract_message_signal
    from twinforge.storage import now_ms

    r = runtime
    await r.update_graph_config(
        GraphConfigUpdate(vault_path=str(tmp_path / "empty"), create_if_missing=True)
    )
    base = now_ms() - 60_000
    for i in range(63):
        e = r.simulator.make(f"请确认样本数量{i}")
        e.occurred_at_ms = base + i
        r.graph.record_ledger_signal(extract_message_signal(e, e.text, r.audit.hash))
        if i == 0:
            with r.graph.connect(write=True) as db:
                db.execute("UPDATE ledger_signals SET updated_at_ms=?", (base - RETENTION_MS,))
    signals = r.graph.list_ledger_signals()
    assert len(signals) == 60 and signals[-1]["title"].endswith("数量3")
    assert r.workbench()["ledger_meta"]["truncated"]
    r.audit.inbound(e)
    with r.audit.connect(write=True) as db:
        db.execute("UPDATE events SET preview_text='样本数量已确认'")
    assert r.workbench()["ledger"]["done"][0]["title"] == "样本数量已确认"
    assert r.graph.list_ledger_signals() == signals


def test_knowledge_cap_after_deduplication(tmp_path):
    (tmp_path / "knowledge").mkdir()
    lines = ["- [ ] 2026-03-03 相同的标题"] * 30 + [f"- [ ] 2026-03-02 合成事项{i}" for i in range(42)]
    (tmp_path / "knowledge/demo.md").write_text("\n".join(lines))
    graph = ContextEngine(tmp_path / "ctx.db", tmp_path)
    graph.rebuild_index()
    board = graph.workbench()
    assert len(board["ledger"]["todo"]) == 40
    assert board["ledger_meta"]["truncated"] and board["ledger_meta"]["total_before_limit"] == 43


def test_readonly_protection_even_inside_writable_graph(client, tmp_path):
    vault = tmp_path / "vault"
    (vault / "people").mkdir(parents=True)
    file = vault / "people/example-person.md"
    file.write_text("---\ntype: person\nname: 示例人物\n---\n简短直接")
    before = file.stat().st_mtime_ns, file.read_bytes()
    update(client, vault_path=str(vault), readonly_style_file=str(file))
    result = client.post("/api/graph/curate/auto", json={"wait": True}).raise_for_status().json()
    assert result["curation"]["status"] == "completed"
    assert "已跳过配置的只读来源" in result["curation"]["warnings"]
    assert before == (file.stat().st_mtime_ns, file.read_bytes())
    assert client.get(URL).json()["style_profile"]["summary"] == "简短直接"


def test_invalid_unicode_in_external_json_is_isolated(client, tmp_path):
    file = tmp_path / "example.json"
    file.write_text(r'{"todo":["\ud800"]}')
    data = update(client, readonly_ledger_file=str(file))
    assert data["external_sources_status"]["readonly_ledger_file"]["status"] == "unavailable"
    assert client.get(URL).raise_for_status().json()["ledger_meta"]["sources"][-1]["warning"]
