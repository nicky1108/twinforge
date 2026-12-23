from dataclasses import replace

import pytest
from twinforge.reply_plugins.material_forward.intent import MaterialIntent, detect_intent
from twinforge.reply_plugins.material_forward.ranking import score
from twinforge.reply_plugins.material_forward.retrieval import MaterialCandidate
from twinforge.reply_plugins.policy import MaterialGrant


def document(title, *, official=False, **fields):
    approval = MaterialGrant(
        source_hash="sample",
        kind="doc_link",
        target_id="node",
        disclosure_scope="workspace_internal",
        reviewed=True,
        official=official,
    )
    return MaterialCandidate(
        title, "live", "sample", "workspace_internal", target_id="node", approval=approval, **fields
    )


def test_core_match_and_kind_only():
    intent = detect_intent("星河云仓的方案发我下")
    assert 65 <= score(intent, document("星河云仓科技实训营分享")) < 85
    assert score(intent, document("星河云仓科技方案", official=True)) >= 85
    assert score(intent, document("星河云仓", official=True)) >= 85
    assert score(intent, document("产品方案", official=True)) == 0
    assert score(MaterialIntent("方案"), document("产品方案", official=True)) == 0
    assert score(MaterialIntent("星河云仓方案"), document("产品方案", official=True)) == 0
    assert score(intent, replace(document("星河云仓方案"), approval=None)) == 0


@pytest.mark.parametrize(
    ("topic", "title"),
    [
        ("星河云仓科技", "星河云仓实训营分享"),
        ("星河云仓", "星河科技云仓评分汇总"),
        ("Orchid spring launch", "Spring Orchid launch briefing"),
    ],
)
def test_fuzzy_overlap_requires_review(topic, title):
    assert 65 <= score(MaterialIntent(topic), document(title)) < 85
    assert 65 <= score(MaterialIntent(topic), document(title, official=True)) < 85


def test_version_format_and_delivery_constraints():
    intent = detect_intent("上次那份产品使用手册 V2 PDF 版再发我一下")
    item = document("产品使用手册 V2.pdf", version="v2", official=True)
    assert score(intent, item) >= 85
    assert score(intent, replace(item, version="v1")) == 0
    assert score(intent, replace(item, extension="docx")) == 0
    assert score(replace(intent, delivery_preference="forward_message"), item) == 0
    assert score(replace(intent, version="正式版"), document("产品使用手册.pdf")) == 0
