"""Read-only, per-turn DingTalk search. Nothing in this module persists results."""

import asyncio
import re
import time
from collections import Counter
from collections.abc import Sequence
from html import unescape
from itertools import zip_longest
from urllib.parse import unquote, urlsplit

from twinforge.config import LiveKnowledgeSpace, Workspace
from twinforge.privacy import credential_values, redact, scopes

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
# Leave question phrases for _FILLER. A bare 有 may also be part of 专有云, 国有企业, etc.
_HAS_QUESTION = r"有(?:没有)?(?:哪些|什么样?|啥)|有没有"
_IN_CONTEXT = re.compile(
    r"(?<![现存所正])在(?!线)([\w .+-]{1,24}?)"
    rf"(?:(?={_HAS_QUESTION}|的|落地)|"
    r"(?:(?<=[中全外]国)|(?<![私专公国所现原已独特]))有(?![限效序机]))"
)
_FILLER = re.compile(
    r"你好|您好|谢谢|多谢|麻烦[您你]?|请问(?:一下|下)?|我?想(?:问问?|了解|咨询)(?:一下|下)?|"
    r"(?:问|了解|咨询)(?:一下|下)|(?:帮我|帮忙)(?:查|找|搜|看)(?:一下|下)?|"
    r"(?:有没有|有)?(?:相关)?资料(?=\s*(?:可以|可否|能|发|给))|"
    r"可不可以|可以|可否|能不能|能否|[请能]?(?:发给?我|给我发?)(?:一份|一下)?(?:看看|看一下)?|"
    rf"现在(?={_HAS_QUESTION})|存在的|涉及哪些|{_HAS_QUESTION}|"
    r"是什么|怎么样?|如何|效果|关于|一下|这个|那个|以及|"
    r"(?<![涉普波提触])及(?![时格早])|(?<![参赋授给赠])与(?!会)|(?<![中饱总求亲温])和(?![谐睦])|"
    r"(?:(?<=项目|目标)|(?<![目标美]))的(?![确士])|[哈呀呢吗啊吧嘛哦啦么]+(?![\u4e00-\u9fff])"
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
    "落地情况": "落地",
}
_TOPIC = re.compile(
    r"产品功能|(?<![很更许诸])多功能|(?<!安)全功能|(?<!提)高功能|功能|案例|方案|白皮书|话术|竞品"
)
_COMPOUND = re.compile(
    r"(?![所现原已]有)[\u4e00-\u9fff]{2}"
    r"(?:门店|行业|场景|产品|系统|平台|服务|管理|客户|能力|模块|文档|资料|手册)"
)
_TERMS = re.compile(r"v?\d+(?:\.\d+)+|[a-z][a-z0-9.+-]{1,24}|[\u4e00-\u9fff]+", re.IGNORECASE)
_VERSION = re.compile(r"v?\d+(?:\.\d+)*", re.IGNORECASE)
_MIN_RETRY_SEC = 0.5
_NODE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,255}")
_DOCS = "https://alidocs.dingtalk.com"
_MARKDOWN_IMAGE = re.compile(
    r"!\[(?:[^\[\]\\\n]++|\\.|\[[^\[\]\n]*\])*\]"  # Alt text, including bracketed labels.
    r"(?:\((?:[^()]++|\([^()]*\))*\)|\[[^\]\n]*\])"  # Inline target (e.g. chart(1).png) or reference.
)
# Match complete tags only. Quoted attributes may contain '>', and Markdown may contain
# literal '<', autolinks and generic types such as List<String>.
_ATTR_VALUE = r"""(?:"[^"]*+"|'[^']*+'|[^\s"'=<>]++)"""
_ATTRS = rf"(?:\s++[a-z_:][\w.:-]*+(?:\s*+=\s*+{_ATTR_VALUE})?)*+\s*+"
_HTML = re.compile(
    r"<!--(?:(?!<!--|-->).)*+-->|"
    rf"<(?P<raw>script|style){_ATTRS}>(?:(?!</?(?P=raw)[\s>]).)*+</(?P=raw)\s*>|"
    rf"</?(?P<tag>[a-z][a-z0-9-]*+){_ATTRS}/?>",
    re.ASCII | re.IGNORECASE | re.DOTALL,
)
_BLOCK_TAG = re.compile(
    r"address|article|aside|blockquote|br|caption|dd|div|dl|dt|fieldset|figcaption|figure|footer|form|"
    r"h[1-6]|header|hr|li|main|nav|ol|p|pre|section|table|tbody|tfoot|thead|tr|ul"
)
_INLINE_TAG = re.compile(
    r"a|abbr|area|audio|b|base|bdi|bdo|body|button|canvas|cite|code|col|colgroup|data|datalist|del|details|"
    r"dfn|dialog|em|embed|font|head|html|i|iframe|img|input|ins|kbd|label|legend|link|mark|menu|meta|meter|"
    r"noscript|object|optgroup|option|output|picture|progress|q|rp|rt|ruby|s|samp|select|slot|small|source|"
    r"span|strike|strong|sub|summary|sup|svg|template|textarea|time|title|track|u|var|video|wbr"
)
_ENTITY = re.compile(r"&#(?:[xX][\da-fA-F]++|\d++);?|&[a-zA-Z]\w*+;", re.ASCII)
# Allow Unicode filenames and balanced parentheses, but never cross Markdown table separators.
_URL_CHAR = r"[\w.~:/?#@!$&*+,;=%-]"
_DATA_URI = re.compile(rf"data:[\w./+;:%=-]*+,{_URL_CHAR}++", re.ASCII | re.IGNORECASE)
_URL = re.compile(
    rf"(<)?https?://(?:(?!https?://){_URL_CHAR}|\({_URL_CHAR}*+\)|（{_URL_CHAR}*+）)++(?(1)>)",
    re.IGNORECASE,
)
_SIGNATURE = re.compile(
    r"[?&](?:amp;)?(?:OSSAccessKeyId|Signature|x-oss-signature)=[!-~]*+", re.IGNORECASE
)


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
    rest = _IN_CONTEXT.sub(r" \1 ", rest)
    rest = _FILLER.sub(" ", rest)
    for compound, stem in _STEMS.items():
        rest = rest.replace(compound, f" {stem} ")
    # Separate topics before stemming so a suffix cannot consume part of a longer product name.
    rest = _TOPIC.sub(r" \g<0> ", rest)
    terms = [word for word in _TERMS.findall(rest) if word not in ("在", "有")]
    ordered = [
        *keywords,
        *(w.rstrip(".") for w in terms if w.isascii()),
        *(w[:2] if _COMPOUND.fullmatch(w) else w for w in terms if not w.isascii()),
    ]
    unique = {}
    for word in ordered:
        unique.setdefault(word.casefold(), word)
    return (" ".join(unique.values())[:100] or clean[:60]).strip()


def _retry_query(query):
    words = query.split()
    core = [word for word in words if not _VERSION.fullmatch(word)]
    if len(words) < 2 or not core or core[0].startswith("-"):
        return ""
    shorter = core[0]
    if len(words) > 2 and len(core) > 1:
        topic = next((w for w in reversed(core[1:]) if _BUSINESS.search(w)), core[1])
        shorter += " " + topic
    return "" if is_sensitive_hr_topic(shorter) else shorter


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
    version = _field(row, "version", "revision")
    return {
        "space_id": space.id,
        **(
            {"version": version}
            if re.fullmatch(r"[\w.-]{1,32}", version) and _redacted(version) == version
            else {}
        ),
        "space_name": space.name,
        "node_id": node,
        "title": _redacted(title)[:300],
        "url": link,
        "extension": ext if re.fullmatch("[a-z0-9]{1,16}", ext) else "",
        "excerpt": "",
        "body_loaded": False,
    }


def _search_rows(data):
    rows = _unwrap(data, ("result", "data", "nodes", "items", "documents", "list"))
    if not isinstance(rows, list):
        raise TypeError("DWS 结果无效")
    return rows


def _documents(rows, space):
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


def _html_separator(match):
    tag = match["tag"]
    if not tag:  # Comment, script or style block.
        return ""
    tag = tag.lower()
    if tag in ("td", "th"):
        return " "
    if _BLOCK_TAG.fullmatch(tag):
        return "\n"
    return "" if _INLINE_TAG.fullmatch(tag) else match[0]


def _decode_entity(match):
    try:
        return unescape(match[0])
    except ValueError:  # Numeric character reference exceeds Python's integer conversion limit.
        return "\ufffd"


def _sensitive_body(text):
    if is_sensitive_hr_topic(text):
        return True
    # Check what a more permissive renderer might join, even for tags we preserve in Markdown.
    if "<" in text:
        plain = re.sub(r"""<(?:[^<>"']++|"[^"]*+"|'[^']*+')*+>""", "", text)
        return plain != text and is_sensitive_hr_topic(plain)
    return False


def _remove_signed_url(match):
    # Signatures use visible ASCII. Keep any adjacent Chinese prose after the last signed field.
    url = match[0]
    end = 0
    for field in _SIGNATURE.finditer(url):
        end = field.end()
    return url[end:]


def _excerpt(data):
    source = _unwrap(data, ("result", "data", "markdown", "content", "text", "documentContent"))
    if not isinstance(source, str):
        return ""
    if _sensitive_body(source):
        return None
    body = _DATA_URI.sub("", source)
    # Inspect encoded alt text and attributes before discarding images and tags.
    decoded = _ENTITY.sub(_decode_entity, body)
    if decoded != source and _sensitive_body(decoded):
        return None
    body = _MARKDOWN_IMAGE.sub("", body)
    body = _HTML.sub(_html_separator, body)
    # Decode complete entities without interpreting query parameters like "&notice" as "&not".
    body = _ENTITY.sub(_decode_entity, body)
    # Also cover bare signed URLs and Markdown reference definitions.
    body = _URL.sub(_remove_signed_url, body)
    body = re.sub(r"\n(?:[ \t\r]*\n)+", "\n\n", body)
    if body != source and _sensitive_body(body):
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

    async def prefetch(self, text, zone, *, include_items=False):
        result = await self.search(text, zone=zone, bypass_trigger=False)
        if include_items:
            return result["formatted_block"] or None, result["items"]
        return result["formatted_block"] or None

    async def search(
        self,
        query,
        *,
        space_ids=None,
        cli_profile=None,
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
        profiles = {s.id: cli_profile or s.cli_profile or self.ws.dingtalk.cli_profile for s in spaces}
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

        async def search_nodes(space, terms, timeout):
            data = await run(
                space,
                "wiki",
                "node",
                "search",
                "--workspace",
                space.workspace_url,
                "--query",
                terms,
                "--limit",
                str(space.max_docs),
                timeout=timeout,
            )
            return _search_rows(data)

        retry = _retry_query(rewritten)

        async def search_space(space):
            # Both launches share a deadline. Only a genuine empty result warrants a broader query.
            async with asyncio.timeout(space.search_timeout_sec) as budget:
                rows = await search_nodes(space, rewritten, space.search_timeout_sec)
                if not rows and retry:
                    remaining = budget.when() - asyncio.get_running_loop().time()
                    if remaining >= _MIN_RETRY_SEC:
                        rows = await search_nodes(space, retry, remaining)
            return _documents(rows, space)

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
