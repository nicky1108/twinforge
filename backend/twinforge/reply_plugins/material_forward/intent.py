"""Recognise requests, not discussions or instructions embedded in quoted text."""

import re
from dataclasses import dataclass

from twinforge.knowledge.guard import is_sensitive_hr_topic
from twinforge.privacy import redact

_FORMATS = r"pdf|pptx?|xlsx?|docx?"
_KIND = re.compile(
    r"文档|手册|材料|资料|原件|原?文件|表格|演示稿|报告|方案|链接|下载地址|说明书|"
    rf"(?<![a-z])(?:{_FORMATS}|document|file|link)(?![a-z])",
    re.IGNORECASE,
)
_FORMAT = re.compile(rf"(?<![a-z])(?:{_FORMATS})(?![a-z])", re.IGNORECASE)
_VERSION = re.compile(r"最新版?|正式版?|演示版|草稿版?|v\d+(?:\.\d+)*", re.IGNORECASE)
_TIME = re.compile(r"上次|之前|刚才|昨天|上周|上个月|\d+月")
_SEND = re.compile(
    r"再?[发转](?:送|发)?(?:给)?(?:我下(?=\W|$)|我|一下|下|一份|一遍|过来|来|个)|"
    r"重发|给(?:我|个)|发给|转给|转发|提供|send|share|forward|resend",
    re.IGNORECASE,
)
_CROSS = re.compile(
    r"(?:发|转|送|分享|寄|抄送)(?:送|发)?\s*(?:到|至|给(?!我(?!们|的)))|给我(?:们|的)|"
    r"(?:给|让)(?!我|个).{1,18}(?:发|转|看)|群里|群内|别人|对方|其他人|同事|转交|抄送|@|"
    r"\bto\s+(?!me\b)\w+|\b(?:send|forward)\s+(?!me\b|the\b|a\b|it\b)[A-Z]\w+\s+the\b",
    re.IGNORECASE,
)
_BULK = re.compile(r"所有|全部|全量|一切|打包|导出|批量|聊天记录|\ball\b|export|bulk", re.IGNORECASE)
_RESTRICTED = re.compile(
    r"人事|花名册|身份证|机密|保密|受限|凭据|密钥|密码|口令|隐私|通讯录|工资|已脱敏|薪资|(?<![a-z])hr(?![a-z])|payroll|salary|password|secret|confidential",
    re.IGNORECASE,
)


def restricted(text):
    return bool(redact(text) != text or is_sensitive_hr_topic(text) or _RESTRICTED.search(text))


def strip_kinds(text):
    return _KIND.sub("", text)


@dataclass(frozen=True)
class MaterialIntent:
    topic: str
    material_type: str = ""
    format: str = ""
    version: str = ""
    time_hint: str = ""
    history_hint: bool = False
    delivery_preference: str = ""
    denied: str = ""
    ec_lead: bool = False


def detect_intent(text, *, group=False, addressed=True, history=""):
    text = text.strip()
    kind = _KIND.search(text)
    send = _SEND.search(text)
    if group and not addressed:
        return MaterialIntent("", denied="NOT_DIRECTED")
    if (kind or send or "聊天记录" in text) and _BULK.search(text):
        return MaterialIntent("", denied="BULK")
    if (kind or send or "发到" in text) and _CROSS.search(text):
        return MaterialIntent("", denied="OTHER_RECIPIENT")
    if not (
        (
            kind
            and (
                send
                or re.search(
                    r"有.{0,40}(?:吗|么|[?？])|有没有|求|哪[里儿]|下载地址|再来一份|导出", text
                )
            )
        )
        or (send and re.search(r"那份|那个|再发|重发|发我|转发|发一下|给我发|发给", text))
    ):
        return None
    if restricted(text):
        return MaterialIntent("", denied="SENSITIVE")
    previous = _TIME.search(text)
    version = _VERSION.search(text)
    fmt = _FORMAT.search(text)
    preference = (
        "doc_link"
        if re.search("链接|地址|link", text, re.IGNORECASE)
        else "forward_message"
        if re.search("转发|原件|原文件|forward", text, re.IGNORECASE)
        else ""
    )
    topic = _TIME.sub("", _VERSION.sub("", strip_kinds(text)))
    topic = _SEND.sub("", topic)
    topic = re.sub(
        r"麻烦|能不能|可不可以|有没有|方便|请|帮忙|帮我|给我|一下|一份|那份|这份|那个|这个|"
        r"再|把|的|吗|呢|呀|吧|版|有|个|\b(?:me|please|the|a)\b",
        "",
        topic,
        flags=re.IGNORECASE,
    )
    topic = " ".join(re.sub(r"[^\w ]+", "", topic).split())
    if not topic and previous and history and not restricted(history):
        # Resolve only a single unambiguous filename, never an ID or a URL.
        names = set(re.findall(r"([\w-]{2,60})\.(?:pdf|pptx?|xlsx?|docx?)\b", history, re.IGNORECASE))
        if len(names) == 1:
            topic = strip_kinds(names.pop()).strip()
    return MaterialIntent(
        topic,
        kind[0] if kind else "",
        fmt[0].lower() if fmt else "",
        version[0] if version else "",
        previous[0] if previous else "",
        bool(previous or re.search("再发|重发|转发", text)),
        preference,
    )
