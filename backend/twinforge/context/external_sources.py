"""Read-only adapters for optional local preferences and work ledgers."""

import json
import re
from dataclasses import dataclass, field

from twinforge.knowledge.guard import is_sensitive_hr_topic
from twinforge.privacy import credential_values, redact_credentials
from twinforge.storage import HostingError

from .ledger_extractor import TAGS
from .sections import HABITS, SECTIONS, normalized_date, sections, work_items

SOURCE_LABELS = {"habits": "配置的习惯文件", "style": "配置的风格文件", "ledger": "外部台账"}
_EXPRESSION_KEYS = ("expression", "style", "communication")
_EXPRESSION_SECTIONS = {
    "风格",
    "表达风格",
    "表达习惯",
    "说话习惯",
    "沟通习惯",
    "回复习惯",
    "语气偏好",
    "措辞",
    "措辞偏好",
    "句长",
    "句长偏好",
    "标点",
    "标点偏好",
    "标点与表情",
    "沟通忌讳",
}
BUCKETS = {
    alias: name
    for name, aliases in {
        "todo": ("todo", "pending", "open", "action"),
        "watch": ("watch", "risk", "follow_up", "monitor"),
        "done": ("done", "completed", "closed"),
    }.items()
    for alias in aliases
}


@dataclass
class Source:
    kind: str
    status: str = "unconfigured"
    warning: str = ""
    updated_at: str = ""
    habits: dict[str, str] = field(default_factory=dict)
    entries: list[dict] = field(default_factory=list)

    def info(self):
        return {
            "source": f"external_{self.kind}",
            "label": SOURCE_LABELS[self.kind],
            "status": self.status,
            "warning": self.warning,
            "updated_at": self.updated_at,
        }


def _string(row, *keys):
    for key in keys:
        value = row.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _habit_key(row, kind, *, expression_only):
    key = _string(row, "key").lower()
    title = _string(row, "title")
    if expression_only:
        # Explicit non-style keys win over incidental mentions of communication.
        if key:
            return "expression" if key in _EXPRESSION_KEYS else None
        if title:
            return "expression" if SECTIONS.get(title.lower(), title) in _EXPRESSION_SECTIONS else None
        return "expression" if kind == "style" else None
    for group, keys, labels in (
        ("expression", _EXPRESSION_KEYS, "表达|沟通|说话|语气|称呼"),
        ("pace", ("pace", "rhythm"), "节奏"),
        ("decision", ("decision", "boundary"), "决策|边界"),
        ("focus", ("focus", "priority"), "焦点|关注"),
    ):
        if key in keys or re.search(labels, title):
            return group
    if kind == "style" and not row.get("key"):
        return "expression"


def _preferences(data, source, *, expression_only):
    if source.kind == "style" and isinstance(data.get("style"), str):
        rows = [data["style"]]
    else:
        names = (
            ("notes", "preferences", "rules", "items", "habits")
            if source.kind == "style"
            else ("items", "habits")
        )
        rows = next((data[k] for k in names if k in data), None)
    if not isinstance(rows, list):
        raise TypeError
    for item in rows:
        row = {"text": item} if isinstance(item, str) else item
        if not isinstance(row, dict) or row.get("enabled") is False or row.get("archived") is True:
            continue
        key = _habit_key(row, source.kind, expression_only=expression_only)
        text = _string(row, "comment", "text", "summary", "description", "content", "rule")
        if not key or not text or (source.kind == "style" and key != "expression"):
            continue
        if _string(row, "rating").lower() in ("avoid", "dislike", "bad", "negative", "禁止"):
            text = "避免：" + text
        source.habits[key] = (source.habits.get(key, "") + "\n" + text).strip()[:8192]
        source.updated_at = max(source.updated_at, normalized_date(row.get("updated_at")))


def _ledger_rows(data):
    if "items" in data:
        if not isinstance(data["items"], list):
            raise TypeError
        for item in data["items"]:
            if isinstance(item, dict):
                yield item
    elif any(k in data for k in BUCKETS):
        for bucket in BUCKETS:
            rows = data.get(bucket, [])
            if not isinstance(rows, list):
                raise TypeError
            for row in rows:
                if isinstance(row, str):
                    row = {"title": row}
                if isinstance(row, dict):
                    yield {**row, "bucket": bucket}
    else:
        raise TypeError


def _ledger(rows, source):
    for row in rows:
        bucket = BUCKETS.get(_string(row, "bucket").lower())
        title, summary = _string(row, "title"), _string(row, "summary")
        tags = row.get("tags")
        tag = (
            tags[0]
            if isinstance(tags, list) and tags and isinstance(tags[0], str)
            else _string(row, "tag")
        )
        label = _string(row, "source_label") or SOURCE_LABELS["ledger"]
        if not title or not bucket or is_sensitive_hr_topic(f"{title} {summary} {tag} {label}"):
            continue
        source.entries.append(
            {
                "bucket": bucket,
                "title": title[:200],
                "summary": summary[:600],
                "tag": tag[:40] or TAGS[bucket],
                "source_label": label[:80],
                "updated_at": normalized_date(row.get("updated_at")) or source.updated_at,
            }
        )


def _parse(raw, source, *, is_json, expression_only=False):
    if is_json:
        data = json.loads(raw)
        if isinstance(data, list):
            data = {"items": data}
        if not isinstance(data, dict):
            raise TypeError
        # Decode JSON escapes before applying credential filters.
        secrets = credential_values().values()

        def clean(value):
            if isinstance(value, str):
                value.encode("utf-8")  # Reject unpaired surrogates before producing a JSON response.
                return redact_credentials(value, secrets)
            if isinstance(value, dict):
                return {k: clean(v) for k, v in value.items()}
            if isinstance(value, list):
                return [clean(v) for v in value]
            return value

        data = clean(data)
        source.updated_at = normalized_date(data.get("updated_at"))
        if source.kind == "ledger":
            _ledger(_ledger_rows(data), source)
        else:
            _preferences(data, source, expression_only=expression_only)
        return
    parts = sections(redact_credentials(raw))
    if source.kind == "ledger":
        page = {"id": "", "name": "", "summary": "", "updated_date": ""}
        _ledger(
            (
                {**entry, "bucket": bucket, "source_label": ""}
                for _, bucket, entry in work_items(parts, page)
            ),
            source,
        )
    elif expression_only:
        # A dedicated plain-text style file needs no heading. Never flatten a
        # mixed document into a style rule for an external recipient.
        if source.kind == "style" and set(parts) == {""}:
            source.habits["expression"] = "\n".join(parts[""])
        else:
            source.habits["expression"] = "\n".join(
                line
                for title, lines in parts.items()
                if title in _EXPRESSION_SECTIONS
                for line in lines
            )
    else:
        for key, title, _ in HABITS:
            if lines := parts.get(title):
                source.habits[key] = "\n".join(lines)
        if source.kind == "style" and not source.habits:
            source.habits["expression"] = "\n".join(line for lines in parts.values() for line in lines)


def _private_source(path, config, vault):
    from . import FOLDERS

    path = path.expanduser()
    if config.readonly_ledger_file and path == config.readonly_ledger_file.expanduser():
        return True
    if path.suffix.lower() != ".md" or not path.is_relative_to(vault):
        return False
    relative = path.relative_to(vault)
    return bool(relative.parts) and relative.parts[0] in (
        *FOLDERS,
        "profile",
        "graph",
        "index.md",
        "FORMAT.md",
    )


def load_sources(config, settings_home, *, include_ledger=True, external_reply_vault=None):
    from .vault_paths import read_readonly_file_bounded

    result = {}
    for kind in SOURCE_LABELS:
        if kind == "ledger" and (not include_ledger or external_reply_vault is not None):
            continue
        path = getattr(config, f"readonly_{kind}_file")
        result[kind] = source = Source(kind)
        if path:
            try:
                if external_reply_vault is not None and _private_source(
                    path, config, external_reply_vault
                ):
                    continue
                raw = read_readonly_file_bounded(path, settings_home=settings_home)
                _parse(
                    raw,
                    source,
                    is_json=path.suffix.lower() == ".json",
                    expression_only=external_reply_vault is not None,
                )
                source.status = "ok"
            except (OSError, HostingError, TypeError, ValueError, RuntimeError, OverflowError):
                result[kind] = Source(kind, "unavailable", "文件不可用，请检查路径、读取权限和内容格式")
    return result
