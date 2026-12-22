"""Shared Markdown vocabulary for indexed pages and read-only sources."""

import re
from collections import defaultdict
from datetime import date, datetime
from zoneinfo import ZoneInfo

from twinforge.config import digest
from twinforge.knowledge.guard import is_sensitive_hr_topic
from twinforge.privacy import redact

HABITS = (
    ("expression", "表达风格", "style"),
    ("pace", "工作节奏", "habits"),
    ("decision", "决策偏好", "boundaries"),
    ("focus", "关注焦点", "ledger"),
)
SYNONYMS = {
    "表达风格": (
        "沟通风格",
        "表达方式",
        "说话风格",
        "语言风格",
        "回复风格",
        "语气风格",
        "语气",
        "称呼与语气",
        "communication style",
        "expression",
        "style",
    ),
    "工作节奏": ("沟通节奏", "时间安排", "响应节奏", "日程节奏", "pace", "rhythm"),
    "决策偏好": ("决策风格", "判断原则", "工作原则", "协作边界", "边界", "decision", "boundary"),
    "关注焦点": ("当前重点", "近期关注", "核心关注", "重点事项", "focus", "priority"),
    "称呼": ("称呼习惯",),
    "语气偏好": ("口吻",),
    "常用表达": ("表达样本",),
    "历史约定": ("近期约定",),
}
BRANCHES = {
    "里程碑": "milestones",
    "决策": "decisions",
    "风险": "risks",
    "事项": "tasks",
}
SECTIONS = {
    **{name: title for title, names in SYNONYMS.items() for name in names},
    "行动项": "事项",
    "action items": "事项",
    "todo": "事项",
    "watch": "风险",
    "done": "已完成",
    "后续跟进": "事项",
    "待办": "事项",
    "待办事项": "事项",
    "我要处理的": "事项",
    "需要关注的": "风险",
    "风险与阻塞": "风险",
    "我已完成的": "已完成",
    "完成事项": "已完成",
    "关键决策": "决策",
    "近期事件": "动态",
}
BUCKETS = {
    "事项": "todo",
    "已完成": "done",
    "风险": "watch",
    "动态": "watch",
    "里程碑": "watch",
    "决策": "watch",
}
LABELS = {
    *SYNONYMS,
    "句长偏好",
    "标点与表情",
    "关系亲疏",
    "沟通忌讳",
    "背景信息",
    *BRANCHES,
    *SECTIONS,
    *BUCKETS,
    "职责",
    "职位",
    "称呼",
    "称呼/语气",
    "主人对该人的总结",
    "与主人的往来事实",
    "状态",
    "摘要",
    "要点",
    *(h[1] for h in HABITS),
}


def normalized_date(value):
    try:
        if type(value) in (int, float) or (isinstance(value, str) and value.isdecimal()):
            seconds = float(value)
            if seconds > 10**11:
                seconds /= 1000
            return datetime.fromtimestamp(seconds, ZoneInfo("Asia/Shanghai")).date().isoformat()
        return date.fromisoformat(str(value)[:10]).isoformat()
    except (OSError, OverflowError, ValueError):
        return ""


def sections(text):
    """Accept ATX headings, labelled lines and ordinary Markdown list items."""
    # Files read directly (profile or external Markdown) can still carry YAML metadata.
    text = re.sub(
        r"\A\ufeff?---[ \t]*\r?\n.*?\r?\n---[ \t]*(?:\r?\n|$)", "", text, count=1, flags=re.DOTALL
    )
    result = defaultdict(list)
    heading = ""
    fence = None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith(("~~~", "```")):
            if fence is None or line.startswith(fence):
                fence = None if fence else line[:3]
            continue
        if not line or fence:
            continue
        if match := re.match(r"^#{1,6}\s+(.+)", line):
            heading = match[1].strip(" #*：:")
            continue
        line = re.sub(r"^(?:[-*+]|\d+[.)])\s+", "", line).replace("**", "").strip()
        key = heading
        if match := re.match(r"^([^：:]{1,24})[：:]\s*(.*)", line):
            label = match[1].strip().lower()
            if label in LABELS:
                key, line = label, match[2]
                if not line:
                    heading = key
        if line:
            result[SECTIONS.get(key.lower(), key)].append(line)
    return result


def first(parts, *labels):
    return next((parts[key][0] for key in labels if parts.get(key)), "")


def display_text(text):
    # Resolve the visible label before reading the title | summary separator.
    return re.sub(r"\[\[([^\]]+)\]\]", lambda m: m[1].split("|")[-1], text)


def brief(text, length=100):
    text = display_text(text)
    return text if len(text) <= length else text[: length - 1] + "…"


def work_items(parts, page, *, knowledge=False):
    """Checkboxes take precedence over section defaults. A planned milestone isn't completed."""
    for section, lines in parts.items():
        for index, line in enumerate(lines):
            check = re.match(r"^\[([ xX])\]\s*", line)
            if check:
                line = line[check.end() :]
            elif (section not in BRANCHES and section not in BUCKETS) or (
                knowledge and section == "动态"
            ):
                continue
            branch = BRANCHES.get(section, "tasks")
            if check:
                bucket = "done" if check[1].lower() == "x" else "todo"
            else:
                bucket = BUCKETS.get(section)
            date = page["updated_date"]
            if match := re.match(r"^(\d{4}-\d{2}-\d{2})\s+", line):
                date, line = match[1], line[match.end() :]
            title, _, summary = display_text(line).replace("｜", "|", 1).partition("|")
            title = redact(title.strip())
            summary = redact(summary.strip() or page["summary"])
            if not title or is_sensitive_hr_topic(" ".join([title, summary, page["name"]])):
                continue
            yield (
                branch,
                bucket,
                {
                    "id": digest(page["id"], section, str(index), title)[:16],
                    "title": title,
                    "summary": summary,
                    "tag": section if section in BRANCHES else "事项" if check else section,
                    "entity_id": page["id"],
                    "entity_name": page["name"],
                    "updated_at": normalized_date(date),
                    "source": "vault",
                    "source_label": "图谱页面",
                    "clickable": bool(page["id"]),
                },
            )
