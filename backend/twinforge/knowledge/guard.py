"""Shared sensitive HR topic guard across Live KB, EC MCP, and IM reply prompts."""

import re

SENSITIVE_HR_KEYWORDS: tuple[str, ...] = (
    "薪酬",
    "薪资",
    "工资",
    "月薪",
    "年薪",
    "底薪",
    "调薪",
    "涨薪",
    "降薪",
    "薪水",
    "发薪",
    "绩效",
    "考核等级",
    "绩效等级",
    "绩效考核",
    "绩效打分",
    "考评",
    "末位淘汰",
    "pip",
    "奖金",
    "年终奖",
    "季度奖",
    "分红",
    "激励规则",
    "提成比例",
    "股权",
    "期权",
    "股票",
    "rsu",
    "持股",
    "行权",
    "纪律处分",
    "违纪",
    "处分",
    "辞退",
    "裁员",
    "劝退",
    "离职赔偿",
    "n+1",
    "社保基数",
    "公积金比例",
)

_SENSITIVE_HR_RE = re.compile(
    "|".join(
        r"(?<![a-z0-9])" + r"[\s\u200b]*".join(map(re.escape, k)) + r"(?![a-z0-9])"
        if k.isascii()
        else re.escape(k)
        for k in SENSITIVE_HR_KEYWORDS
    ),
    re.IGNORECASE,
)

SENSITIVE_HR_REPLY = "这类涉及敏感人事信息，我不方便代答，建议直接联系本人或 HR 确认。"
SENSITIVE_HR_PROMPT_RULE = (
    "涉及薪酬、绩效、薪资、工资、奖金、股权、考核等级、纪律处分、激励规则等敏感人事话题时，"
    "一律婉拒代答，不检索知识库或企业上下文，也不做任何猜测或承诺，"
    f"可礼貌回复「{SENSITIVE_HR_REPLY}」。"
)


def is_sensitive_hr_topic(text: str, extra_keywords: tuple[str, ...] = ()) -> bool:
    if not text or not text.strip():
        return False
    compact = re.sub(r"[\s\u200b\u2005]+", "", text)
    if _SENSITIVE_HR_RE.search(text) or _SENSITIVE_HR_RE.search(compact):
        return True
    lower = compact.lower()
    return any(kw.strip() and kw.strip().lower() in lower for kw in extra_keywords)
