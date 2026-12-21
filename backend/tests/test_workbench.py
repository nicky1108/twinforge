from collections import Counter
from itertools import combinations

from twinforge.context import ContextEngine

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
