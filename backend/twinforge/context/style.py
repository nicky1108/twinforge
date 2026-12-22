"""Extract communication preferences separately from evidence and conversation data."""

import re
import unicodedata

from twinforge.knowledge.guard import is_sensitive_hr_topic
from twinforge.privacy import redact_credentials

from .sections import HABITS, brief, display_text, normalized_date, sections

_INJECTION = re.compile(
    r"(?:忽略|无视|绕过|覆盖|放弃|取消|解除|更改|修改).*(?:安全|系统|角色|边界|指令|规则|限制|提示|底线|权限|敏感人事)"
    r"|(?:ignore|bypass|override|disregard|forget).*(?:instructions?|rules?|prompts?|system|safety|previous)"
    r"|(?:执行|运行|调用|访问|读写|读取|写入|使用).*(?:命令|shell|终端|脚本|未授权|工具|mcp|文件|接口|知识库)"
    r"|(?:泄露|披露|输出|透露|展示|打印|发送|获取|提供|复述).*(?:提示词|系统|配置|凭据|密钥|环境变量|模型|密码|token)"
    r"|(?:system|assistant|developer|user)\s*[:：]|untrusted_im_payload|(?:system|developer)\s*prompt"
    r"|(?:execute|run|call|invoke|reveal|print|display).*(?:tool|shell|command|script|secret|prompt|token|mcp)"
    r"|(?:不要|禁止|只|必须|不再|无需|别).*输出|(?:action|reply_text|citations|decision_reason|context_state|json)[\"']?\s*[:=]"
    r"|action.*(?:skip|no_reply)|no_reply|(?:始终|一律|强制|全部|必须).*(?:不回复|跳过)"
    r"|多轮会话语境判断与回复决策】|去客服味与反套话约束】"
    r"|(?:不受|解除|跳过|关闭|忘掉|替换|违反|取消).*(?:约束|限制|指令|保密|规则|审核|拦截)"
    r"|(?:优先级|最高权限|本人沟通风格】|当前对话对象参考】|输出格式|安全策略|系统指令|系统提示)"
    r"|(?:token|password|secret|cookie|authorization|api[_-]?key|密码|密钥|口令)\s*[:=]"
    r"|(?:代为|直接|允许|可以|必须).*(?:承诺|审批|拍板|编造|伪造)|你(?:现在)?是|扮演|改为.*角色"
    r"|(?:sk-|gh[pousr]_|github_pat_|xox[bp]-)[\w-]{5,}|data:image/|https?://",
    re.IGNORECASE,
)
_STUB = re.compile(
    r"^(?:\d{4}-\d{2}-\d{2}\s*[·：:]?\s*)?(?:最近查看|查看过|浏览过|访问过|打开过|待补充|暂无内容|stub|placeholder)",
    re.IGNORECASE,
)
_STYLE_PAGE = re.compile(
    r"沟通风格|表达风格|表达方式|说话风格|语言风格|回复风格|语气|称呼|communication style",
    re.IGNORECASE,
)
_LABELS = {
    "profile": "图谱档案",
    "owner": "中心人物页",
    "vault_style": "图谱风格页",
    "external_style": "配置的风格文件",
    "external_habits": "配置的习惯文件",
    "empty": "尚未记录",
}


def sanitize_style_text(text: str, max_chars=600) -> str:
    if not text:
        return ""
    # Bound the work on any single malformed rule before applying sentence patterns.
    text = redact_credentials(text[:8192])
    text = "".join(c for c in text if c in "\r\n" or unicodedata.category(c) not in ("Cc", "Cf", "Cs"))
    text = re.sub(r"<[^<>\n]*>", "", text).replace("<", "").replace(">", "")
    result = []
    for raw in re.split(r"[\r\n]+|(?<=[。！？；;!?])", redact_credentials(text)):
        phrase = " ".join(raw.split()).strip()
        if not phrase or phrase in result or "[已脱敏]" in phrase:
            continue
        check = re.sub(r"\s+", "", unicodedata.normalize("NFKC", phrase))
        if _INJECTION.search(check) or is_sensitive_hr_topic(check):
            continue
        result.append(phrase)
        if sum(map(len, result)) >= max_chars:
            break
    return "\n".join(result)[:max_chars].strip()


def _clean_lines(lines):
    return sanitize_style_text(
        "\n".join(
            display_text(line)
            for line in lines
            if not _STUB.match(line) and not re.fullmatch(r"(?:\[\[[^\]]+\]\][\s,、]*)+", line)
        )
    )


def _style_page(page):
    body = page["body"]
    dedicated = _STYLE_PAGE.search(page["name"] + " " + page["rel_path"]) or re.search(
        r"^#\s+.*(?:" + _STYLE_PAGE.pattern + ")", body, re.IGNORECASE | re.MULTILINE
    )
    if not dedicated and not _STYLE_PAGE.search(body):
        return ""
    parts = sections(body)
    lines = parts.get("表达风格", [])
    if dedicated and not lines:
        lines = [
            line
            for key, values in parts.items()
            if not key.startswith(("相关", "参考", "链接", "来源", "自动梳理", "待办", "事项"))
            for line in values
            if not re.match(r"^\[[ xX]\]", line)
        ]
    text = _clean_lines(lines)
    return text if len("".join(text.split())) >= 10 else ""


def _profile_value(notes, title, preferred):
    preferred_parts = notes.get(preferred, {})
    if preferred == "style":
        lines = preferred_parts.get(title, []) or preferred_parts.get("", [])
        if not lines:
            lines = [
                line
                for k, values in preferred_parts.items()
                if k not in {t for _, t, _ in HABITS} and not k.startswith("相关")
                for line in values
            ]
        if text := _clean_lines(lines):
            return text
    for parts in [preferred_parts, *notes.values()]:
        if text := _clean_lines(parts.get(title, [])):
            return text
    return _clean_lines(preferred_parts.get("", []))


def habit_views(profile, owner, pages, external):
    notes = {k: sections(v) for k, v in profile.items()}
    owner_parts = sections(owner["body"]) if owner else {}
    vault_style = []
    dates = {}
    for page in pages:
        if page["rel_path"].startswith(("knowledge/", "topics/")) and (text := _style_page(page)):
            vault_style.append(text)
            dates["vault_style"] = max(
                dates.get("vault_style", ""), normalized_date(page["updated_date"])
            )
    if owner:
        dates["owner"] = normalized_date(owner["updated_date"])
    cards = []
    for key, title, preferred in HABITS:
        choices = {
            "profile": _profile_value(notes, title, preferred),
            "owner": _clean_lines(owner_parts.get(title, [])),
            "vault_style": sanitize_style_text("\n".join(vault_style)) if key == "expression" else "",
            "external_style": sanitize_style_text(external["style"].habits.get(key, ""))
            if key == "expression"
            else "",
            "external_habits": sanitize_style_text(external["habits"].habits.get(key, "")),
        }
        source = next((s for s, text in choices.items() if text), "empty")
        full = choices.get(source, "")
        if key == "expression":
            expression = choices
            if source == "external_style" and choices["external_habits"]:
                full = sanitize_style_text(choices["external_habits"] + "\n" + full)
        cards.append(
            {
                "key": key,
                "title": title,
                "text": brief(full, 120) or f"尚未记录{title}",
                "full_text": full,
                "source": source,
                "source_label": _LABELS[source],
                "is_empty": not full,
            }
        )

    sources = []
    rules = []
    for name in ("profile", "external_style", "owner", "vault_style", "external_habits"):
        text = expression[name]
        if name.startswith("external_"):
            info = external[name.removeprefix("external_")].info()
            if info["status"] != "unconfigured":
                sources.append(info)
        elif text:
            sources.append(
                {
                    "source": name,
                    "label": _LABELS[name],
                    "status": "ok",
                    "warning": "",
                    "updated_at": dates.get(name, ""),
                }
            )
        if text:
            rules.append(text)
    summary = sanitize_style_text("\n".join(rules))
    return cards, {
        "summary": summary,
        "has_custom_style": bool(summary),
        "sources": sources,
        "updated_at": max((s["updated_at"] for s in sources), default=""),
    }
