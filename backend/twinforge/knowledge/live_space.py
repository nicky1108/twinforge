"""Read-only, per-turn DingTalk search. Nothing in this module persists results."""

import asyncio
import re
import time
from collections import Counter
from collections.abc import Sequence
from itertools import zip_longest
from urllib.parse import unquote, urlsplit

from twinforge.config import LiveKnowledgeSpace, Workspace
from twinforge.context import scopes
from twinforge.privacy import credential_values, redact

from .guard import is_sensitive_hr_topic

_BUSINESS = re.compile(
    r"产品|功能|方案|案例|标杆|场景|白皮书|手册|话术|竞品|竞对|对比|优势|差异|版本|特性|部署|私有化|"
    r"安全合规|集成|接入|API|SDK|MCP|架构|演示|POC|文档|资料|指南|FAQ|行业|客户|售前|交付|套餐",
    re.IGNORECASE,
)
_CHAT = re.compile(
    r"(?:你好|您好|早上好|早安|晚安|在吗|在么|谢谢|多谢|收到|好的?|可以|明白|ok|嗯|哈|辛苦了?|"
    r"hi|hello|[啊哦呀啦呢哟嘛的])++",
    re.IGNORECASE,
)
_NOISE = re.compile(r"https?://[^\s，。！？]+|@[^\s，。！？,!?]+|\[(?:图片|语音|引用)\]", re.IGNORECASE)
_FILLER = re.compile(
    r"请问一下|请问|我想了解一下|麻烦问下|帮我查一下|有没有|发我一份|给我看看|能不能|可以吗|"
    r"是什么|怎么样|有哪些|谢谢|一下|这个|那个|[哈呀呢吗的]"
)
_STEMS = {
    "连锁门店": "连锁",
    "零售连锁": "零售",
    "餐饮连锁": "餐饮",
    "私有化部署": "私有化",
    "客户案例": "案例",
    "解决方案": "方案",
    "产品白皮书": "白皮书",
    "竞品对比": "竞品",
}
_COMPOUND = re.compile(
    r"[\u4e00-\u9fff]{2}(?:门店|行业|场景|方案|案例|产品|系统|平台|服务|管理|客户|能力|模块|文档|资料|手册|白皮书)"
)
_TERMS = re.compile(r"v?\d+(?:\.\d+)+|[a-z][a-z0-9.+-]{1,24}|[\u4e00-\u9fff]+", re.IGNORECASE)
_NODE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,255}")
_DOCS = "https://alidocs.dingtalk.com"


def _clean(text):
    return _NOISE.sub(" ", text).strip()


def _matches(text, spaces):
    lower = text.casefold()
    return [
        keyword
        for space in spaces
        if space.enabled
        for keyword in space.topic_keywords
        if keyword.casefold() in lower
    ]


def should_search_live_kb(text: str, spaces: Sequence[LiveKnowledgeSpace] = ()) -> tuple[bool, str]:
    if is_sensitive_hr_topic(text):
        return False, "SENSITIVE_HR_TOPIC"
    clean = _clean(text)
    compact = re.sub(r"[\W_]+", "", clean)
    if len(compact) < 2 or _CHAT.fullmatch(compact):
        return False, "CHITCHAT"
    if _BUSINESS.search(clean) or _matches(clean, spaces):
        return True, "MATCHED"
    return False, "NON_BUSINESS"


def build_search_query(text: str, spaces: Sequence[LiveKnowledgeSpace] = ()) -> str:
    clean = _clean(text)
    keywords = _matches(clean, spaces)
    rest = clean
    for word in sorted(set(keywords), key=len, reverse=True):
        rest = re.sub(re.escape(word), " ", rest, flags=re.IGNORECASE)
    rest = _FILLER.sub(" ", rest)
    for compound, stem in _STEMS.items():
        rest = rest.replace(compound, f" {stem} ")
    rest = _COMPOUND.sub(lambda m: " " + m[0][:2] + " ", rest)
    terms = _TERMS.findall(rest)
    ordered = [
        *keywords,
        *(w.rstrip(".") for w in terms if w.isascii()),
        *(w for w in terms if not w.isascii()),
    ]
    unique = {}
    for word in ordered:
        unique.setdefault(word.casefold(), word)
    return (" ".join(unique.values())[:100] or clean[:60]).strip()


def _redacted(text):
    for secret in credential_values().values():
        text = text.replace(secret, "[已脱敏]")
    return redact(text)


def _field(data, *keys):
    for key in keys:
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _unwrap(data, keys):
    # Both commands may wrap the useful data in multiple success envelopes.
    for _ in range(8):
        if not isinstance(data, dict):
            return data
        if data.get("success") is False or data.get("error"):
            raise ValueError("DWS 请求失败")
        key = next((k for k in keys if k in data), None)
        if key is None:
            return data
        data = data[key]
    raise ValueError("DWS 返回层级异常")


def _document(row, space):
    if not isinstance(row, dict):
        return None
    title = _field(row, "title", "name", "nodeName", "documentName")
    if not title or is_sensitive_hr_topic(title):
        return None
    node = _field(row, "nodeId", "node_id", "id")
    if not _NODE.fullmatch(node) or _redacted(node) != node:
        node = ""
    link = _field(row, "url", "nodeUrl", "docUrl", "documentUrl", "link")
    if link:
        try:
            parsed = urlsplit(link)
        except ValueError:
            return None
        if (
            parsed.scheme != "https"
            or parsed.netloc.lower() != "alidocs.dingtalk.com"
            or not parsed.path.strip("/")
            or re.search(r"[\s\\\x00-\x1f]", link)
            or _redacted(unquote(link)) != unquote(link)
        ):
            return None
        path = parsed.path.rstrip("/")
        link = _DOCS + path
        if len(link) > 1024:
            return None
        if not node and (match := re.fullmatch(r"/i/nodes/([a-zA-Z0-9_-]+)", path)):
            node = match[1]
    elif node:
        link = f"{_DOCS}/i/nodes/{node}"
    else:
        return None
    ext = _field(row, "extension", "fileExtension", "ext", "fileType").lower().lstrip(".")
    if row.get("isFolder") or _field(row, "type", "nodeType").lower() in ("folder", "directory"):
        ext = "folder"
    return {
        "space_id": space.id,
        "space_name": space.name,
        "node_id": node,
        "title": _redacted(title)[:300],
        "url": link,
        "extension": ext if re.fullmatch("[a-z0-9]{1,16}", ext) else "",
        "excerpt": "",
        "body_loaded": False,
    }


def _documents(data, space):
    rows = _unwrap(data, ("result", "data", "nodes", "items", "documents", "list"))
    if not isinstance(rows, list):
        raise TypeError("DWS 结果无效")
    docs = [doc for row in rows if (doc := _document(row, space))]
    return sorted(docs, key=lambda doc: doc["extension"] == "folder")[: space.max_docs]


def _merge(groups, limit):
    urls, nodes = set(), set()
    output = []
    for folder in (False, True):
        rows = ([d for d in group if (d["extension"] == "folder") == folder] for group in groups)
        for row in zip_longest(*rows):
            for doc in row:
                if not doc or doc["url"] in urls or doc["node_id"] in nodes:
                    continue
                urls.add(doc["url"])
                if doc["node_id"]:
                    nodes.add(doc["node_id"])
                output.append(doc)
                if len(output) == limit:
                    return output
    return output


def _excerpt(data):
    body = _unwrap(data, ("result", "data", "markdown", "content", "text", "documentContent"))
    if not isinstance(body, str):
        return ""
    body = re.sub(r"data:[^\s,]*,[^\s)\"']+", "", body, flags=re.IGNORECASE)
    body = re.sub(r"\n(?:[ \t\r]*\n)+", "\n\n", body)
    if is_sensitive_hr_topic(body):
        return None
    return _redacted(body.strip())[:1200]


def format_live_block(query, items):
    if not items:
        return ""
    block = f"【实时钉钉知识库命中】（检索词：{query}）"
    for i, item in enumerate(items, 1):
        heading = f"\n{i}. {item['title']}（{item['space_name']}）\n{item['url']}"
        if len(block) + len(heading) > 4500:
            break
        block += heading
        if item["excerpt"]:
            block += ("\n" + item["excerpt"])[: 4500 - len(block)]
    return block


class LiveKnowledgeService:
    def __init__(self, ws: Workspace):
        self.ws = ws

    async def prefetch(self, text, zone):
        result = await self.search(text, zone=zone, bypass_trigger=False)
        return result["formatted_block"] or None

    async def search(
        self,
        query,
        *,
        space_ids=None,
        dws_profile=None,
        zone="owner_self",
        bypass_trigger=True,
        read_body=True,
    ):
        # cli_manager shares process helpers with the Agent layer, which imports the guard.
        from twinforge.connectors import cli_manager

        start = time.monotonic()
        spaces = [
            s
            for s in self.ws.live_knowledge_spaces
            if s.enabled
            and s.disclosure_scope in scopes(zone)
            and (space_ids is None or s.id in space_ids)
        ]
        response = {
            "ok": True,
            "twin_id": self.ws.workspace_id,
            "triggered": False,
            "blocked_reason": None,
            "rewritten_query": "",
            "profile_used": None,
            "searched_spaces": [],
            "items": [],
            "formatted_block": "",
            "space_errors": [],
        }

        def done(reason=None):
            return {
                **response,
                "blocked_reason": reason,
                "latency_ms": round((time.monotonic() - start) * 1000),
            }

        matched, reason = should_search_live_kb(query, spaces)
        if reason == "SENSITIVE_HR_TOPIC" or not (matched or bypass_trigger):
            return done(reason)
        if not spaces:
            return done("NO_ENABLED_SPACES")
        clean = _clean(_redacted(query))
        spaces.sort(key=lambda s: not _matches(clean, [s]))
        rewritten = build_search_query(clean, spaces)
        if not rewritten or rewritten.startswith("-") or "\x00" in rewritten:
            return done("EMPTY_QUERY")
        if is_sensitive_hr_topic(rewritten):
            return done("SENSITIVE_HR_TOPIC")
        profiles = {s.id: dws_profile or s.dws_profile or self.ws.dingtalk.dws_profile for s in spaces}
        response.update(
            triggered=True,
            rewritten_query=rewritten,
            profile_used=profiles[spaces[0].id],
            searched_spaces=list(profiles),
        )
        binary = cli_manager.resolve_cli_binary("dws")
        if not binary:
            response["space_errors"] = [
                {"space_id": s.id, "code": "DWS_UNAVAILABLE", "message": "未安装 dws"} for s in spaces
            ]
            return done()
        env = cli_manager.cli_subprocess_env(cli_manager.real_user_home())

        async def run(space, *args, timeout):
            profile = profiles[space.id]
            argv = [
                binary,
                *(["--profile", profile] if profile else []),
                *args,
                "--format",
                "json",
                "--yes",
            ]
            return await cli_manager.run_cli_json(argv, env, timeout=timeout)

        async def search_space(space):
            data = await run(
                space,
                "wiki",
                "node",
                "search",
                "--workspace",
                space.workspace_url,
                "--query",
                rewritten,
                "--limit",
                str(space.max_docs),
                timeout=space.search_timeout_sec,
            )
            return _documents(data, space)

        results = await asyncio.gather(*(search_space(s) for s in spaces), return_exceptions=True)
        groups = []
        for space, result in zip(spaces, results):
            if isinstance(result, BaseException):
                timeout = isinstance(result, TimeoutError)
                response["space_errors"].append(
                    {
                        "space_id": space.id,
                        "code": "SEARCH_TIMEOUT" if timeout else "SEARCH_FAILED",
                        "message": "检索超时" if timeout else "检索失败，请检查空间地址和账号权限",
                    }
                )
            else:
                groups.append(result)
        items = _merge(groups, min(10, sum(s.max_docs for s in spaces)))
        if read_body and items:
            items = await self._read(items, {s.id: s for s in spaces}, run)
        response.update(items=items, formatted_block=format_live_block(rewritten, items))
        return done()

    @staticmethod
    async def _read(items, spaces, run):
        deadline = time.monotonic() + max(s.read_timeout_sec for s in spaces.values())
        semaphore = asyncio.Semaphore(2)
        counts = Counter()
        selected = []

        async def read(doc, space):
            async with semaphore:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return
                data = await run(
                    space,
                    "doc",
                    "read",
                    "--node",
                    doc["url"],
                    timeout=min(remaining, space.read_timeout_sec),
                )
                excerpt = _excerpt(data)
                if excerpt is None:
                    return doc["url"]
                if excerpt:
                    doc.update(excerpt=excerpt, body_loaded=True)

        for doc in items:
            space = spaces[doc["space_id"]]
            if doc["extension"] == "adoc" and counts[space.id] < space.max_read:
                counts[space.id] += 1
                selected.append(read(doc, space))
                if len(selected) == 4:
                    break
        results = await asyncio.gather(*selected, return_exceptions=True)
        blocked = {url for url in results if isinstance(url, str)}
        return [doc for doc in items if doc["url"] not in blocked]
