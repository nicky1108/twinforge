from unittest.mock import AsyncMock

import pytest
from twinforge.config import Workspace
from twinforge.knowledge.live_space import LiveKnowledgeService
from twinforge.reply_plugins.material_forward.intent import detect_intent
from twinforge.reply_plugins.material_forward.plugin import FALLBACK


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("把产品方案转给 Bob", "OTHER_RECIPIENT"),
        ("把文件发给另一个群", "OTHER_RECIPIENT"),
        ("导出所有文件", "BULK"),
        ("把所有资料打包发我", "BULK"),
        ("薪资文件发我", "SENSITIVE"),
        ("把人事资料发我", "SENSITIVE"),
    ],
)
def test_rejections(text, reason):
    assert detect_intent(text).denied == reason


def test_slots_and_addressing():
    assert detect_intent("这份手册写得很清晰") is None
    intent = detect_intent("上次那份产品使用手册 V2 PDF 版再发我一下")
    assert intent.topic == "产品使用" and intent.material_type == "手册" and intent.version == "V2"
    assert intent.format == "pdf" and intent.history_hint
    assert detect_intent("文件发我", group=True, addressed=False).denied == "NOT_DIRECTED"


@pytest.mark.parametrize(
    "kind",
    [
        "方案",
        "报告",
        "手册",
        "演示稿",
        "表格",
        "文档",
        "材料",
        "资料",
        "文件",
        "说明书",
        "原件",
        "链接",
        "下载地址",
        "PDF",
        "ppt",
        "PPTX",
        "XLS",
        "xlsx",
        "Doc",
        "DOCX",
        "document",
        "File",
        "LINK",
    ],
)
def test_core_topic_and_kind(kind):
    intent = detect_intent(f"星河云仓的{kind}发我下")
    assert intent.topic == "星河云仓" and intent.material_type == kind
    if kind == "document":
        assert not intent.format


async def test_live_prefetch_single_search():
    live = LiveKnowledgeService(Workspace())
    items = [{"title": "Guide", "node_id": "guide"}]
    live.search = AsyncMock(return_value={"formatted_block": "context", "items": items})
    assert await live.prefetch("Guide", "internal_dm", include_items=True) == ("context", items)
    live.search.assert_awaited_once()


@pytest.mark.parametrize(
    ("text", "expected", "kind"),
    [
        ("发我产品介绍链接", "auto_send", "doc_link"),
        ("发我产品使用手册.pdf", "auto_send", "forward_message"),
        ("产品方案发我一下", "review", "doc_link"),
        ("把使用手册发我", "review", "forward_message"),
        ("把方案发我", "fallback", ""),
        ("星河云仓的方案发我下", "fallback", ""),
        ("发我不存在的文档", "fallback", ""),
        ("把产品方案发给 Bob", "deny", ""),
    ],
)
async def test_material_decisions(runtime, text, expected, kind):
    r = runtime
    await r.update_reply_plugin("material_forward", {"enabled": True, "mode": "live"})
    engine = r.scheduler.plugins
    turn = engine.prepare(r.simulator, [r.simulator.make(text)], "batch")
    engine.plan(turn, "https://example.invalid/draft")
    plan = turn.plan
    assert plan.audit.decision == expected and plan.audit.delivery_kind == kind
    assert "draft" not in plan.text
    if expected == "fallback":
        assert plan.text == FALLBACK
    if expected == "auto_send":
        assert plan.audit.top_score >= 85 and plan.audit.filtered_count > 0
