"""Local action signals. Never persist message IDs, full transcripts or attachments."""

import re

from twinforge.config import digest
from twinforge.knowledge.guard import is_sensitive_hr_topic
from twinforge.privacy import credential_values, redact
from twinforge.storage import now_ms

from .sections import normalized_date

RETENTION_MS = 30 * 86_400_000
TAGS = {"todo": "待办", "watch": "关注", "done": "已完成"}
PLATFORMS = {"dingtalk": "钉钉", "feishu": "飞书", "simulator": "模拟器"}
PLACEHOLDER = re.compile(r"\d+\s*字(?:\s*·\s*\d+\s*张图片)?|\d+\s*张图片")
_CHAT = re.compile(
    r"(?:好的?|收到|嗯+|ok|okay|thanks?|thx|谢谢|多谢|辛苦了?|哈哈+|明白|了解|行|可以|没问题|"
    r"没毛病|赞|加油|早安|晚安|[\s\W_])++",
    re.IGNORECASE,
)
_DONE = re.compile(
    r"已完成|搞定了?|已处理|已提交|已发送|已发你|已发给|已同步|已确认|已更新|已修复|已解决|已上线|已闭环|\b(?:done|closed)\b",
    re.IGNORECASE,
)
_TODO = re.compile(
    r"待办|todo|麻烦|请帮忙|帮忙看|帮我看|确认一下|需要确认|请确认|评审|审批|尽快|今天内|下班前|今晚前|"
    r"明天前|周[一二三四五六日天]前|截止|deadline|ddl|催一下|跟进|安排一下|同步一下|发我|处理一下|"
    r"回复一下|需要你|等你确认|请查收",
    re.IGNORECASE,
)
_WATCH = re.compile(
    r"风险|阻塞|卡住|延期|延误|告警|故障|异常|报错|bug|注意|关注一下|需要关注|进展|进度|排期|上线|"
    r"发布|灰度|客户反馈|客诉|投诉|升级处理|里程碑|待定|观察",
    re.IGNORECASE,
)
_CREDENTIAL = re.compile(
    r"""(?:token|secret|password|cookie|authorization|api[_-]?key|密码|密钥|口令)\s*['"]?\s*[:=：]"""
    r"|(?:sk-|gh[pousr]_|github_pat_|xox[bp]-)[\w-]{6,}|data:image/|-----BEGIN .*PRIVATE KEY",
    re.IGNORECASE,
)


def normalize_title(title):
    return re.sub(r"[\W_]+", "", title).casefold()


def _bucket(text, directed):
    if any(
        not re.search(
            r"(?:还没|未|待|不要|没|没有|尚未|not)\s*$",
            text[max(0, m.start() - 20) : m.start()],
            re.IGNORECASE,
        )
        for m in _DONE.finditer(text)
    ):
        return "done"
    if _TODO.search(text) or (
        directed and re.search(r"[?？]|看下|看看|怎么看|什么时候|能否|能不能", text)
    ):
        return "todo"
    if _WATCH.search(text):
        return "watch"


def extract_message_signal(event, clean_text, audit_hash):
    group = event.conversation_type == "group"
    if (
        event.event_kind != "message_received"
        or event.is_bot
        or event.is_mention_all
        or (group and not event.is_from_owner and not event.is_mention_owner)
        or any(b.kind == "unsupported" for b in event.blocks)
    ):
        return None
    return _extract(
        clean_text,
        event.connector_id,
        audit_hash(event.conversation_id),
        event.occurred_at_ms,
        group and event.is_mention_owner,
    )


def _extract(text, connector_id, conv_hash, occurred_at_ms, directed=False):
    now = now_ms()
    if not text or occurred_at_ms < now - RETENTION_MS or is_sensitive_hr_topic(text):
        return None
    text = redact(text)
    if _CREDENTIAL.search(text) or any(v in text for v in credential_values().values()):
        return None
    text = re.split(r"(?:^|\n)\s*\[(?:引用|转发)\]", text, maxsplit=1)[0]
    text = re.sub(r"^(?:\s*@[^\s，,：:]+[\s，,：:]++)+", "", text)
    text = re.sub(r"https?://[^\s，。！？]+", "", text, flags=re.IGNORECASE)
    text = " ".join(text.split())
    if len(normalize_title(text.replace("[已脱敏]", ""))) < 6 or _CHAT.fullmatch(text):
        return None
    bucket = _bucket(text, directed)
    if not bucket:
        return None
    text = text.strip(" ，,。!！?？；;：:、")
    title = re.split(r"[。!！?？；;]|\.(?:\s|$)", text, maxsplit=1)[0][:36].strip(" ，,：:、")
    if not normalize_title(title):
        return None
    updated = min(now, occurred_at_ms)
    return {
        "dedup_key": digest(conv_hash, bucket, normalize_title(title)),
        "connector_id": connector_id,
        "conv_hash": conv_hash,
        "bucket": bucket,
        "title": title,
        "summary": text[:80],
        "tag": TAGS[bucket],
        "source_label": "近期消息 · " + PLATFORMS.get(connector_id, "其他"),
        "updated_at": normalized_date(updated),
        "updated_at_ms": updated,
    }


def legacy_signals(audit):
    """A read-only fallback for older databases. No mention flag survives for group messages."""
    rows = audit.rows("""SELECT e.preview_text, e.connector_id, e.conv_hash, e.occurred_at_ms
        FROM (SELECT * FROM events ORDER BY id DESC LIMIT 200) e
        WHERE e.event_kind='message_received' AND e.conv_type='dm' AND e.msg_kind='text'
        AND NOT EXISTS (SELECT 1 FROM decisions d WHERE d.trace_id=e.trace_id AND
          (d.reason_code IN ('SELF_LOOP','OFFICIAL_ACCOUNT','UNSUPPORTED_TYPE','OWNER_REPLIED')
           OR d.reason_code LIKE 'BLOCKED_%'))""")
    for row in rows:
        text = (row["preview_text"] or "").strip()
        if not text or PLACEHOLDER.fullmatch(text):
            continue
        if signal := _extract(text, row["connector_id"], row["conv_hash"], row["occurred_at_ms"] or 0):
            yield signal
