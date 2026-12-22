"""Offline Live Knowledge Space contracts, including real process cancellation."""

import asyncio
import os
import secrets
import sys
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError
from twinforge.agents import AgentResponse
from twinforge.config import LiveKnowledgeSpace, Settings, Workspace
from twinforge.connectors import cli_manager
from twinforge.knowledge import ONLINE, LiveKnowledgeService, is_sensitive_hr_topic
from twinforge.knowledge.live_space import (
    _excerpt,
    _retry_query,
    build_search_query,
    should_search_live_kb,
)

API = "/api/knowledge/live-spaces"
DOCS = "https://alidocs.dingtalk.com/i/nodes/"
SPACE = {"id": "demo", "name": "示例空间", "workspace_url": "space-demo"}


def space(uid="demo", **values):
    return LiveKnowledgeSpace(**{**SPACE, "id": uid, "workspace_url": "space-" + uid, **values})


@pytest.mark.parametrize(
    "address",
    [
        "http://example.org/wiki",
        "-flag",
        "a b",
        "https://user@example.org/wiki",
        "https://example.org:0/wiki",
        "https://example.org/wiki?token=" + secrets.token_hex(),
    ],
)
def test_invalid_space(address):
    with pytest.raises(ValidationError):
        space(workspace_url=address)


def test_space_config(monkeypatch):
    s = space(workspace_url=" https://example.org/wiki/?track=1#foo ", topic_keywords=[" A ", "a", ""])
    assert s.workspace_url == "https://example.org/wiki"
    assert s.disclosure_scope == "external_safe" and s.topic_keywords == ["A"]
    assert space().max_docs == 5 and space().max_read == 2
    with pytest.raises(ValidationError):
        Workspace(live_knowledge_spaces=[s, s])
    sentinel = secrets.token_hex()
    monkeypatch.setenv("SAMPLE_SECRET", sentinel)
    for values in (
        {"name": sentinel},
        {"topic_keywords": [sentinel]},
        {"cli_profile": sentinel},
        {"search_timeout_sec": 31},
        {"max_docs": 21},
        {"max_read": -1},
    ):
        with pytest.raises(ValidationError):
            space(**values)


@pytest.mark.parametrize(
    "text",
    [
        "薪酬",
        "绩 效",
        "薪资",
        "工\u2005资",
        "奖\u200b金",
        "股权",
        "期权",
        "考核等级",
        "纪律处分",
        "pIp",
        "年终奖",
        "RSU",
        "n + 1",
        "P I P",
    ],
)
async def test_sensitive_never_searches(monkeypatch, text):
    runner = AsyncMock()
    monkeypatch.setattr(cli_manager, "run_cli_json", runner)
    monkeypatch.setattr(cli_manager, "resolve_cli_binary", lambda _: pytest.fail("不应探测 dws"))
    service = LiveKnowledgeService(Workspace(live_knowledge_spaces=[space()]))
    for bypass in (False, True):
        result = await service.search(text + "产品案例", bypass_trigger=bypass)
        assert not result["triggered"] and result["blocked_reason"] == "SENSITIVE_HR_TOPIC"
        assert result["items"] == result["searched_spaces"] == []
    runner.assert_not_called()


def test_trigger_and_compact_query():
    spaces = [
        space(topic_keywords=["某产品", "Alpha"]),
        space("disabled", enabled=False, topic_keywords=["天气"]),
    ]
    for text in (
        "你好",
        "在吗？",
        "@小王\u2005  谢谢！",
        "ok",
        "收到[图片]",
        "[引用] https://example.org/API",
    ):
        assert should_search_live_kb(text, spaces) == (False, "CHITCHAT")
    assert should_search_live_kb("今天的天气", spaces) == (False, "NON_BUSINESS")
    assert not is_sensitive_hr_topic("pipeline")
    for term in ("产品", "API", "poc", "解决方案", "客户案例", "ALPHA"):
        assert should_search_live_kb(term, spaces) == (True, "MATCHED")
    assert (
        build_search_query("@同事\u2005请问一下某产品的连锁门店案例有没有？", spaces)
        == "某产品 连锁 案例"
    )
    assert (
        build_search_query("帮我查一下alpha v2.5 API api 竞品对比[语音]，谢谢", spaces)
        == "Alpha v2.5 API 竞品"
    )
    assert (
        build_search_query(
            "零售连锁、餐饮连锁、私有化部署、客户案例、解决方案、产品白皮书、制造行业、教育服务、仓储管理"
        )
        == "零售 餐饮 私有化 案例 方案 白皮书 制造 教育 仓储"
    )
    assert len(build_search_query("很长" * 100)) <= 100


@pytest.mark.parametrize(
    "text,expected",
    [
        (
            "你好，想了解一下千问办公有哪些产品功能和客户案例，有资料可以发我吗？",
            "千问办公 产品功能 案例",
        ),
        ("千问办公在制造业有什么落地的客户案例吗？效果怎么样？", "千问办公 制造业 落地 案例"),
        ("您好，我想问一下示例办公在金融行业有落地案例吗？", "示例办公 金融 落地 案例"),
        ("问一下示例办公产品功能与方案及白皮书，可以给我看看吗？", "示例办公 产品功能 方案 白皮书"),
        ("了解一下 Alpha v2.5 API 的落地情况如何？发我一份竞品话术吧", "Alpha v2.5 API 落地 竞品 话术"),
        ("想问问示例办公在制造业有哪些私有化部署方案，能发我么？", "示例办公 制造业 私有化 方案"),
        ("在线办公有什么样的功能？资料可以发我看看吗？", "在线办公 功能"),
        ("我想了解下 Alpha 在制造业的方案，可以发给我看一下吗？", "Alpha 制造业 方案"),
        ("请问千问办公现在有哪些版本和报价？", "千问办公 版本 报价"),
        ("现在有没有千问办公的客户案例？", "千问办公 案例"),
        ("千问办公存在的部署问题有哪些方案？", "千问办公 部署问题 方案"),
        ("千问办公在中国有落地案例吗？", "千问办公 中国 落地 案例"),
        ("千问办公涉及哪些安全合规标准？", "千问办公 安全合规标准"),
        ("碳中和行业有没有什么落地方案？", "碳中和行业 落地 方案"),
        ("千问办公有没有及时响应的售后方案？", "千问办公 及时响应 售后 方案"),
        ("多部门参与协同办公的方案怎么落地？", "多部门参与协同办公 方案 落地"),
        ("千问办公多功能白板方案介绍", "千问办公 多功能 白板 方案 介绍"),
        ("全功能和高功能白板的安全功能", "全功能 高功能 白板 安全 功能"),
        ("项目目标的更多功能", "项目目标 更多 功能"),
        ("涉及合规的项目参与及及时响应方案", "涉及合规 项目参与 及时响应 方案"),
    ],
)
def test_conversational_search_query(text, expected):
    assert should_search_live_kb(text) == (True, "MATCHED")
    assert build_search_query(text) == expected


@pytest.mark.parametrize(
    "context",
    [
        "专有云",
        "公有云",
        "私有云",
        "国有企业",
        "所有部门",
        "所有行业",
        "现有环境",
        "现有系统",
        "新能源行业",
    ],
)
def test_search_preserves_context_words(context):
    assert build_search_query(f"千问办公在{context}有什么部署方案？") == f"千问办公 {context} 部署 方案"


@pytest.mark.parametrize(
    "text,expected",
    [
        ("请问千问办公现在有哪些版本和报价？", "千问办公 版本"),
        ("现在有没有千问办公的客户案例？", "千问办公"),
        ("千问办公涉及哪些安全合规标准？", "千问办公"),
        ("千问办公 v2.5 有什么新功能？", "千问办公 功能"),
        ("千问办公 V2", "千问办公"),
        ("2.5 V2.1", ""),
        ("Alpha v2.5 部署方案", "Alpha 方案"),
    ],
)
def test_retry_keeps_product_anchor(text, expected):
    assert _retry_query(build_search_query(text)) == expected


def node(uid, ext="adoc", **extra):
    return {"nodeId": uid, "title": "示例-" + uid, "extension": ext, **extra}


@pytest.fixture
def dws(monkeypatch):
    runner = AsyncMock()
    monkeypatch.setattr(cli_manager, "resolve_cli_binary", lambda name: "dws")
    monkeypatch.setattr(cli_manager, "run_cli_json", runner)
    return runner


def test_live_search_retry_and_clean_excerpt(client, dws):
    assert client.post(API, json=SPACE).is_success
    image = "https://oss.example.org/chart(1).png?Expires=123&OSSAccessKeyId=demo&Signature=fake"
    body = (
        f'<span style="color: red">制造业</span>案例\n![图表 [1]]({image} "示意图")\n'
        f'<img src="{image}"><span>部署周期</span>为两周。<br>{image}'
    )
    dws.side_effect = [
        {"result": {"nodes": []}},
        {"data": [node("found"), node("private", title="薪酬方案")]},
        {"result": {"markdown": body}},
    ]
    result = client.post(
        API + "/search",
        json={
            "query": "千问办公在制造业有什么落地的客户案例吗？效果怎么样？",
            "zone": "internal_dm",
            "bypass_trigger": False,
        },
    ).json()
    first, retry, read = [c.args[0] for c in dws.await_args_list]
    assert first[first.index("--query") + 1] == result["rewritten_query"] == "千问办公 制造业 落地 案例"
    assert retry[retry.index("--query") + 1] == "千问办公 案例"
    assert read[1:3] == ["doc", "read"]
    assert [item["node_id"] for item in result["items"]] == ["found"]
    excerpt = result["items"][0]["excerpt"]
    assert excerpt.split() == ["制造业案例", "部署周期为两周。"]
    assert excerpt in result["formatted_block"]
    for fragment in ("oss.example.org", "Expires", "OSSAccessKeyId", "Signature", "<span", "<img"):
        assert fragment not in str(result)


async def test_sensitive_excerpt_blocked_before_and_after_stripping_markup(dws):
    dws.side_effect = [
        [node("alt"), node("split")],
        {"markdown": "![薪酬](image.png)示例"},
        {"markdown": "薪<span>酬</span>"},
    ]
    service = LiveKnowledgeService(Workspace(live_knowledge_spaces=[space()]))
    result = await service.search("方案")
    assert not result["items"] and not result["formatted_block"]


@pytest.mark.parametrize(
    "body",
    [
        "版本 <v2.0 升级说明，支持私有化部署和全部核心功能。",
        "响应时间<v2基准，支持千问办公全部功能，部署周期>1天。",
        "延迟 < 200ms ... 版本 <v2.0 或 List<String> 支持",
        "版本 <v2.0\n> 引用说明",
        f"<{DOCS}abc123>",
        "<https://example.org/guide?x=1&notice=demo>",
    ],
)
def test_excerpt_preserves_markdown_angle_brackets(body):
    assert _excerpt(body) == body


@pytest.mark.parametrize(
    "body,expected",
    [
        ("|方案图|https://oss.example.org/a.png?Signature=abc|部署周期2周|", "|方案图||部署周期2周|"),
        (
            "图：https://oss.example.org/a.png?Signature=abc（见下图）部署周期两周",
            "图：（见下图）部署周期两周",
        ),
        (
            "详见https://oss.example.org/a.png?Signature=abc这是紧跟的正文，下一句",
            "详见这是紧跟的正文，下一句",
        ),
        ("[图]: https://oss.example.org/chart(1).png?x-oss-signature=fake！正文", "[图]: ！正文"),
        ("图![示意][1]\n[1]: https://oss.example.org/a?x=1&amp;OSSAccessKeyId=demo", "图\n[1]:"),
        ("<https://oss.example.org/a?Signature=abc>正文", "正文"),
        ("图https://oss.example.org/示例(1).png?Signature=abc|周期", "图|周期"),
        ("图https://oss.example.org/示例（1）.png?Signature=abc之后", "图之后"),
        ("https://oss.example.org/a?name=示意图&Signature=abc部署", "部署"),
        (
            "图一https://oss.example.org/a?Signature=abc图二https://oss.example.org/b?Signature=def正文",
            "图一图二正文",
        ),
        ("|图|data:image/png;base64,ABC|部署周期|", "|图||部署周期|"),
    ],
)
def test_signed_urls_stop_at_markdown_and_text_boundaries(body, expected):
    assert _excerpt(body) == expected


def test_excerpt_strips_real_html_beside_markdown():
    body = (
        '版本 <v2.0 <span title="x > y">支持</span>List<String><!-- 说明 -->'
        "<script>if (a < b) foo()</script><style>div {color: red}</style>&amp;更多"
    )
    assert _excerpt(body) == "版本 <v2.0 支持List<String>&更多"


def test_invalid_numeric_entity_does_not_hide_following_text():
    entity = "&#" + "9" * 5000 + ";"
    assert _excerpt(entity + "部署方案") == "\ufffd部署方案"
    assert _excerpt(entity + "薪<span>酬</span>") is None


def test_excerpt_separates_html_headings_and_table_cells():
    body = (
        "<h1>选型</h1><h6>费用</h6><table><tr><th>版本</th><th>价格</th></tr>"
        "<tr><td>专业版</td><td>按人头</td></tr></table>详情"
    )
    assert _excerpt(body).split() == ["选型", "费用", "版本", "价格", "专业版", "按人头", "详情"]


@pytest.mark.parametrize(
    "body",
    [
        "![薪酬](image.png)",
        "薪<span>酬</span>",
        "薪<!-- -->酬",
        "薪![alt](image.png)酬",
        "<b>&#x85aa;&#x916c;</b>",
        "薪<td>酬</td>",
        "版本 <v2.0 薪<span>酬</span>",
        "薪https://oss.example.org/a?Signature=abc酬",
        "薪<custom-tag>酬</custom-tag>",
        '薪<custom-tag title="a > b">酬</custom-tag>',
        '薪<span data-名称="示例">酬</span>',
        "薪&lt;span&gt;酬&lt;/span&gt;",
        "![&#x85aa;&#x916c;](image.png)",
        "![薪<span>酬</span>](image.png)",
        "data:image/png;base64,ABC薪酬",
        "薪data:image/png;base64,ABC酬",
    ],
)
def test_excerpt_rejects_sensitive_content_before_and_after_cleanup(body):
    assert _excerpt(body) is None


async def test_retry_only_empty_space_with_remaining_budget(dws):
    ws = Workspace(live_knowledge_spaces=[space("hit"), space("empty", search_timeout_sec=2)])
    calls = []

    async def fake(argv, env, *, timeout):
        key = argv[argv.index("--workspace") + 1]
        calls.append((key, argv[argv.index("--query") + 1], timeout))
        if key == "space-hit":
            return [node("ok")]
        await asyncio.sleep(0.02)
        return {"data": {"items": []}}

    dws.side_effect = fake
    result = await LiveKnowledgeService(ws).search("Alpha 方案", read_body=False)
    assert [d["node_id"] for d in result["items"]] == ["ok"] and not result["space_errors"]
    assert [q for key, q, _ in calls if key == "space-hit"] == ["Alpha 方案"]
    empty = [(q, timeout) for key, q, timeout in calls if key == "space-empty"]
    assert [q for q, _ in empty] == ["Alpha 方案", "Alpha"]
    assert 0 < empty[1][1] < empty[0][1] == 2


async def test_skip_retry_when_too_little_budget_remains(dws):
    async def slow_miss(argv, env, *, timeout):
        await asyncio.sleep(0.6)
        return []

    dws.side_effect = slow_miss
    service = LiveKnowledgeService(Workspace(live_knowledge_spaces=[space(search_timeout_sec=1)]))
    result = await service.search("Alpha 方案")
    assert not result["items"] and not result["space_errors"]
    dws.assert_awaited_once()


async def test_stalled_retry_cannot_outlive_space_timeout(dws):
    async def fake(argv, env, *, timeout):
        if "Alpha 方案" in argv:
            return []
        await asyncio.sleep(60)

    dws.side_effect = fake
    service = LiveKnowledgeService(Workspace(live_knowledge_spaces=[space(search_timeout_sec=1)]))
    async with asyncio.timeout(2):
        result = await service.search("Alpha 方案")
    assert dws.await_count == 2
    assert not result["items"] and result["space_errors"][0]["code"] == "SEARCH_TIMEOUT"


@pytest.mark.parametrize(
    "query,response",
    [
        ("方案", []),
        ("薪 示例 资资料", []),  # Dropping the middle term would create a sensitive query.
        ("Alpha 方案", TimeoutError),
        ("Alpha 方案", {"success": False, "error": "failed"}),
        ("Alpha 方案", [node("private", title="薪酬方案")]),
    ],
)
async def test_no_retry_without_safe_shorter_query_or_genuine_miss(dws, query, response):
    dws.side_effect = [response]
    result = await LiveKnowledgeService(Workspace(live_knowledge_spaces=[space()])).search(query)
    assert not result["items"] and dws.await_count == 1


async def test_search_concurrent_priority_interleave_filter_and_scope(dws):
    started = asyncio.Event()
    pending = set()
    ws = Workspace(
        live_knowledge_spaces=[
            space("a", max_docs=10),
            space("b", topic_keywords=["示例"]),
            space("c"),
            space("d", enabled=False),
            space("e", disclosure_scope="owner_only", topic_keywords=["保密"]),
            space("f", disclosure_scope="workspace_internal"),
        ]
    )

    async def fake(argv, env, *, timeout):
        assert argv[:4] == ["dws", "wiki", "node", "search"]
        assert argv[-3:] == ["--format", "json", "--yes"] and timeout == 8
        key = argv[argv.index("--workspace") + 1]
        pending.add(key)
        if len(pending) == 3:
            started.set()
        await asyncio.wait_for(started.wait(), 1)
        if key == "space-a":
            return {
                "success": True,
                "result": {
                    "nodes": [
                        node("folder", "adoc", isFolder=True),
                        node("a1"),
                        node("a2"),
                        node("private", title="绩 效考核"),
                        node("evil", url="https://example.org"),
                        node("bad", url="https://user@alidocs.dingtalk.com/"),
                        node("--flag"),
                        node("duplicate", url=DOCS + "b2?q=ignored"),
                    ]
                },
            }
        if key == "space-b":
            return {
                "data": {
                    "documents": [
                        node("b1", url=DOCS + "b1?ref=foo#fragment"),
                        node("b2"),
                        node("a1"),
                    ]
                }
            }
        return {"success": False, "error": "sensitive-error"}

    dws.side_effect = fake
    service = LiveKnowledgeService(ws)
    result = await service.search("示例", zone="external", bypass_trigger=False, read_body=False)
    assert result["searched_spaces"] == ["b", "a", "c"]
    assert [item["node_id"] for item in result["items"]] == ["b1", "a1", "b2", "a2", "folder"]
    assert all(item["url"] == DOCS + item["node_id"] for item in result["items"])
    assert result["space_errors"][0]["space_id"] == "c" and "sensitive-error" not in str(result)
    assert (await service.search("保密", zone="internal_dm", bypass_trigger=False))[
        "blocked_reason"
    ] == "NON_BUSINESS"
    assert dws.await_count == 3


async def test_bounded_body_loading_and_redaction(dws, runtime):
    runtime.ws.live_knowledge_spaces = [space("a", max_read=3, max_docs=12), space("b", max_read=2)]
    private = secrets.token_hex()
    active = peak = 0
    read = []

    async def fake(argv, env, *, timeout):
        nonlocal active, peak
        if "search" in argv:
            rows = (
                [
                    node("sheet", "axls"),
                    node("doc"),
                    node("hr"),
                    node("timeout"),
                    node("skip"),
                    node("pdf", "pdf"),
                    node("folder", "folder"),
                ]
                if "space-a" in argv
                else [node("body"), node("x", "able"), node("y", "amind")]
            )
            return {"result": {"items": rows}}
        assert argv[1:4] == ["doc", "read", "--node"] and 0 < timeout <= 8
        uid = argv[4].split("/")[-1]
        read.append(uid)
        active += 1
        peak = max(active, peak)
        await asyncio.sleep(0.01)
        active -= 1
        if uid == "hr":
            return {"result": {"content": "x" * 1300 + "工资"}}
        if uid == "timeout":
            raise TimeoutError
        return {
            "data": {
                "markdown": f"云端示例正文\n\n\ndata:image/png;base64,ABC\nBearer {private}\n"
                + "例" * 2000
            }
        }

    dws.side_effect = fake
    result = await runtime.live_kb.search("示例产品")
    assert peak == 2 and read == ["body", "doc", "hr", "timeout"]
    items = {item["node_id"]: item for item in result["items"]}
    assert "hr" not in items and not items["timeout"]["body_loaded"]
    assert items["timeout"]["url"] == DOCS + "timeout"
    assert items["doc"]["body_loaded"] and len(items["doc"]["excerpt"]) == 1200
    assert "已脱敏" in str(items) and private not in str(result) and "data:image" not in str(result)
    assert len(result["formatted_block"]) <= 4500
    for path in runtime.folder.glob("*.db*"):
        assert "云端示例正文".encode() not in path.read_bytes()


async def test_limits_per_space_and_global(dws):
    service = LiveKnowledgeService(
        Workspace(live_knowledge_spaces=[space(str(i), max_read=1) for i in range(6)])
    )

    async def fake(argv, env, *, timeout):
        if "search" in argv:
            return {"result": [node(argv[5] + str(i)) for i in range(5)]}
        return {"result": "例" * 1500}

    dws.side_effect = fake
    result = await service.search("方案")
    assert len(result["items"]) == 10 and sum(d["body_loaded"] for d in result["items"]) == 4
    assert len(result["formatted_block"]) == 4500


@pytest.mark.parametrize(
    "request_profile,override,default,expected",
    [
        ("manual", "custom", "demo", "manual"),
        (None, "custom", "demo", "custom"),
        (None, None, "demo", "demo"),
        (None, None, None, None),
    ],
)
async def test_profile_order(dws, request_profile, override, default, expected):
    ws = Workspace(live_knowledge_spaces=[space(cli_profile=override)])
    ws.dingtalk.cli_profile = default
    dws.side_effect = [{"result": [node("test")]}, {"result": {"text": "内容"}}]
    result = await LiveKnowledgeService(ws).search("资料", cli_profile=request_profile)
    assert result["profile_used"] == expected
    for call in dws.await_args_list:
        argv = call.args[0]
        if expected:
            assert argv[1:3] == ["--profile", expected]
        else:
            assert "--profile" not in argv


async def settle(runtime):
    async with asyncio.timeout(5):
        await asyncio.gather(*runtime.scheduler.tasks, return_exceptions=True)


async def test_simulator_injects_clean_live_document_into_reply_prompt(runtime, dws):
    runtime.ws.live_knowledge_spaces = [space(topic_keywords=["千问办公"])]
    dws.side_effect = [
        [node("guide")],
        {"markdown": "<span>支持协作编辑</span>![](https://oss.example.org/a.png?Signature=fake)"},
    ]
    runtime.router.generate = AsyncMock(return_value=AgentResponse(reply_text="示例回复"))
    event = runtime.simulator.make(
        "你好，想了解一下千问办公有哪些产品功能和客户案例，有资料可以发我吗？"
    )
    await runtime.scheduler.inbound(event, 0.01)
    await settle(runtime)
    assert dws.await_count == 2 and "千问办公 产品功能 案例" in dws.await_args_list[0].args[0]
    prompt = runtime.router.generate.await_args.args[0].prompt()
    assert DOCS + "guide" in prompt and "支持协作编辑" in prompt
    assert "Signature" not in prompt and "<span" not in prompt


async def test_parallel_silence_independent_block_no_persistence(runtime, monkeypatch):
    from threading import Event

    runtime.ws.live_knowledge_spaces = [space()]
    local, live = Event(), Event()
    marker = "云端示例正文" + secrets.token_hex(12)

    def prefetch(events, conv_ctx):
        local.set()
        assert live.wait(timeout=1)
        return {"blocks": [{"id": "graph", "layer": "graph", "text": "本地材料"}]}

    async def cloud(text, zone):
        live.set()
        assert await asyncio.to_thread(local.wait, 1)
        return marker

    monkeypatch.setattr(runtime.scheduler, "_prefetch", prefetch)
    monkeypatch.setattr(runtime.live_kb, "prefetch", cloud)
    runtime.router.generate = AsyncMock(
        return_value=AgentResponse(reply_text=marker, citations=[marker])
    )
    await runtime.scheduler.inbound(runtime.simulator.make("产品资料"), 0.05)
    await settle(runtime)
    request = runtime.router.generate.await_args.args[0]
    assert [b["layer"] for b in request.context_blocks] == ["graph", "live_kb"]
    assert request.context_blocks[-1] == {"id": "live_kb", "layer": "live_kb", "text": marker}
    assert runtime.audit.counts()["sent"] == 1
    for path in runtime.folder.glob("*"):
        if path.is_file():
            assert marker.encode() not in path.read_bytes()


@pytest.mark.parametrize("slow", [False, True])
async def test_live_error_does_not_break_silence(runtime, monkeypatch, slow):
    runtime.ws.live_knowledge_spaces = [space()]
    finished = asyncio.Event()

    async def failing(*args):
        try:
            if slow:
                await asyncio.sleep(60)
            raise RuntimeError
        finally:
            finished.set()

    monkeypatch.setattr(runtime.live_kb, "prefetch", failing)
    await runtime.scheduler.inbound(runtime.simulator.make("产品资料"), 0.02)
    await settle(runtime)
    assert finished.is_set() and runtime.audit.counts()["sent"] == 1
    assert "PREFETCH_FAILED" not in str(runtime.audit.recent())


@pytest.mark.parametrize("action", ["reply", "read", "recall", "merge"])
@pytest.mark.parametrize("query", ["产品资料", "Alpha 方案"])
async def test_live_child_reaped_on_cancellation(runtime, tmp_path, action, query):
    binary = tmp_path / "dws"
    binary.write_text(f"""#!{sys.executable}
import os, sys, time
from pathlib import Path
if sys.argv[sys.argv.index('--query') + 1] == 'Alpha 方案':
    print('[]')
    sys.exit()
Path(__file__ + '.pid').write_text(str(os.getpid()))
time.sleep(60)
""")
    binary.chmod(0o700)
    runtime.ws.live_knowledge_spaces = [space()]
    await runtime.scheduler.inbound(runtime.simulator.make(query), 4)
    path = tmp_path / "dws.pid"
    async with asyncio.timeout(2):
        while not path.is_file() or not path.read_text():
            await asyncio.sleep(0.01)
    pid = int(path.read_text())
    event = (
        runtime.simulator.make("薪酬") if action == "merge" else runtime.simulator.make(action=action)
    )
    await runtime.scheduler.inbound(event, 0.02)
    await settle(runtime)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    assert runtime.audit.counts()["sent"] == int(action == "merge")


def test_live_api_workspace_isolation_and_events(client, dws):
    assert client.post(
        "/api/workspaces", json={"workspace_id": "other", "display_name": "隔离"}
    ).is_success
    assert client.get(API).json()["items"] == []
    with client.websocket_connect("/ws/events") as ws:
        assert ws.receive_json()["type"] == "connected"
        response = client.post(API, json=SPACE)
        assert response.status_code == 201
        assert ws.receive_json() == {"type": "live_spaces_updated", "count": 1, "twin_id": "default"}
    assert client.post(API, json=SPACE).status_code == 409
    assert client.post(API, json={**SPACE, "workspace_url": "-bad"}).status_code == 422
    assert client.get(API + "?workspace=other").json()["items"] == []
    assert client.get(API).json()["items"][0]["workspace_url"] == SPACE["workspace_url"]

    def adapter(suffix=""):
        data = client.get("/api/knowledge/sources" + suffix).json()
        return next(a for a in data["adapters"] if a["type"] == "dingtalk_doc")

    assert adapter()["available"] and not adapter("?workspace=other")["available"]
    assert not ONLINE["dingtalk_doc"].health_check()["available"]
    url = API + "/demo"
    assert client.patch(url, json={"enabled": False}).json()["enabled"] is False
    assert not adapter()["available"]
    assert client.patch(url, json={"id": "mismatch"}).status_code == 422
    assert client.patch(url, json={"max_read": 9}).status_code == 422
    assert client.patch(url, json={"unknown": 0}).status_code == 422
    assert client.patch(url, json={"cli_profile": "sample-profile"}).is_success
    assert client.patch(url, json={"cli_profile": None}).json()["cli_profile"] is None
    assert (
        client.put(url, json={"name": "测试修改", "workspace_url": "sample-id"}).json()["id"] == "demo"
    )
    assert Settings().load().live_knowledge_spaces[0].name == "测试修改"
    search = API + "/search"
    assert client.post(search, json={"query": "  "}).status_code == 422
    assert client.post(search, json={"query": "测试", "space_ids": ["unknown"]}).status_code == 422
    for q, bypass, reason in (("薪酬", True, "SENSITIVE_HR_TOPIC"), ("谢谢", False, "CHITCHAT")):
        data = client.post(search, json={"query": q, "bypass_trigger": bypass}).json()
        assert not data["triggered"] and data["blocked_reason"] == reason
    dws.assert_not_called()
    dws.side_effect = [{"data": {"nodes": [node("found")]}}, {"result": {"content": "测试摘要"}}]
    data = client.post(
        search, json={"query": "测试", "space_ids": ["demo"], "cli_profile": "manual"}
    ).json()
    assert data["triggered"] and data["items"][0]["excerpt"] == "测试摘要"
    assert data["profile_used"] == "manual" and "实时钉钉知识库" in data["formatted_block"]
    assert client.delete(url).is_success and not Settings().load().live_knowledge_spaces
    for method in ("PUT", "PATCH", "DELETE"):
        assert client.request(method, url, json=SPACE).status_code == 404


async def test_dws_missing(runtime):
    runtime.ws.live_knowledge_spaces = [space()]
    result = await runtime.live_kb.search("文档")
    assert result["items"] == [] and result["space_errors"][0]["code"] == "DWS_UNAVAILABLE"


async def test_live_excerpts_never_share_next_session(runtime, monkeypatch):
    runtime.ws.live_knowledge_spaces = [space()]
    mock = AsyncMock(side_effect=["第一份云文档", None, "第二份云文档", None])
    monkeypatch.setattr(runtime.live_kb, "prefetch", mock)
    runtime.router.generate = AsyncMock(return_value=AgentResponse(reply_text="测试回复"))
    for _ in range(4):
        await runtime.scheduler.inbound(runtime.simulator.make("产品资料"), 0.01)
        await settle(runtime)
    first, local, second, next_local = [c.args[0] for c in runtime.router.generate.await_args_list]
    assert len({first.session, local.session, second.session}) == 3
    assert local.session == next_local.session
    assert "云文档" not in local.prompt() + next_local.prompt()


async def test_space_revocation_during_prefetch(runtime, monkeypatch):
    await runtime.add_live_space(space())
    started = asyncio.Event()

    async def retrieve(*args):
        started.set()
        return "只读材料"

    monkeypatch.setattr(runtime.live_kb, "prefetch", retrieve)
    runtime.router.generate = AsyncMock(return_value=AgentResponse(reply_text="测试回复"))
    await runtime.scheduler.inbound(runtime.simulator.make("产品资料"), 0.1)
    await asyncio.wait_for(started.wait(), 1)
    await runtime.update_live_space("demo", {"disclosure_scope": "owner_only"})
    await settle(runtime)
    assert "只读材料" not in runtime.router.generate.await_args.args[0].prompt()
    assert runtime.audit.counts()["sent"] == 1


async def test_partial_search_timeout_and_credential_links(dws):
    ws = Workspace(live_knowledge_spaces=[space("a"), space("b")])
    private = secrets.token_urlsafe()
    dws.side_effect = [
        TimeoutError,
        {
            "data": [
                node("bad", url=DOCS + "bad?token=" + private),
                node("ok", url=DOCS + "ok?track=1#part"),
            ]
        },
    ]
    result = await LiveKnowledgeService(ws).search("业务文档", read_body=False)
    assert result["space_errors"][0]["code"] == "SEARCH_TIMEOUT"
    assert [d["url"] for d in result["items"]] == [DOCS + "ok"]
    assert private not in str(result)


def test_cli_profile_migrates_executable_specific_config(client):
    from twinforge.config import LEGACY_PROFILE_FIELD

    old = Workspace.model_validate({"dingtalk": {LEGACY_PROFILE_FIELD: "demo-profile"}})
    assert old.dingtalk.cli_profile == "demo-profile"
    assert LEGACY_PROFILE_FIELD not in old.dingtalk.model_dump()
    data = space().model_dump()
    data.pop("cli_profile")
    response = client.post(API, json={**data, LEGACY_PROFILE_FIELD: "example"})
    assert response.raise_for_status().json()["cli_profile"] == "example"
    patch = client.patch(API + "/" + data["id"], json={LEGACY_PROFILE_FIELD: "updated"})
    assert patch.raise_for_status().json()["cli_profile"] == "updated"
