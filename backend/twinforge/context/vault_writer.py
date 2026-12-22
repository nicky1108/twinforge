"""Merge model suggestions into Markdown. Only the marked body block is managed."""

import json
import os
import re
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

import yaml

from twinforge.config import digest
from twinforge.storage import now_ms

from . import link, markdown
from .curation import CurationStatus, clean
from .vault_paths import validate_vault_path

FOLDERS_BY_TYPE = {
    "person": "people",
    "org": "orgs",
    "project": "projects",
    "topic": "topics",
    "knowledge": "knowledge",
    "source": "sources",
}
START = "<!-- twinforge:auto-curation:start -->"
END = "<!-- twinforge:auto-curation:end -->"
INSIGHTS = "graph/auto-insights.md"
SUMMARY = "graph/curation-summary.json"


def atomic_write_text(target: Path, content: str):
    tmp_path = None
    try:
        with NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=target.parent,
            prefix=".twinforge-tmp-",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = Path(tmp.name)
            tmp.write(content)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_path, target)
    except BaseException:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise


def _target(root, rel):
    path = root / rel
    if not path.is_relative_to(root) or ".." in path.parts or not path.resolve().is_relative_to(root):
        raise ValueError("目标路径越界")
    for part in (path, *path.parents):
        if part.is_symlink():
            raise ValueError("目标路径包含符号链接")
        if part == root:
            break
    if path.exists() and not path.is_file():
        raise ValueError("目标不是普通文件")
    return path


def load_summary(root):
    try:
        path = _target(root, SUMMARY)
        if not path.is_file() or path.stat().st_size > 512 * 1024:
            return CurationStatus()
        data = json.loads(path.read_text("utf-8"))
        if not isinstance(data, dict) or data.get("status") != "completed":
            return CurationStatus()
        record = CurationStatus.model_validate(
            {k: data[k] for k in CurationStatus.model_fields if k in data}
        )
        for key in ("run_id", "agent_id", "model_used", "summary", "error"):
            setattr(record, key, clean(getattr(record, key), 2000))
        record.written_files = [
            clean(p, 1024)
            for p in record.written_files
            if not Path(p).is_absolute() and ".." not in Path(p).parts
        ]
        record.warnings = [clean(w) for w in record.warnings]
        return record
    except (OSError, ValueError, RuntimeError, RecursionError):
        return CurationStatus()


def _replace_block(body, lines, eol):
    block = eol.join([START, *lines, END])
    if START not in body and END not in body:
        return (body + eol * 2 if body else "") + block + eol
    before, _, after = body.partition(START)
    _, end, tail = after.partition(END)
    if body.count(START) != 1 or body.count(END) != 1 or not end:
        raise ValueError("自动梳理标记不完整")
    return before + block + tail


def _merge_block(body, item, eol):
    lines = []
    if item.get("summary"):
        lines.append("- 摘要：" + item["summary"])
    lines.extend("- " + fact for fact in item.get("facts", []))
    if not lines:
        return body
    return _replace_block(body, ["## 自动梳理补充", *lines], eol)


def _render(raw, uid, item, edges, resolve):
    eol = "\r\n" if raw and "\r\n" in raw else "\n"
    bom = "\ufeff" if raw and raw.startswith("\ufeff") else ""
    if raw is not None:
        # Parse normalized YAML but retain the exact original bytes outside the managed block.
        meta, _ = markdown(raw.removeprefix(bom).replace("\r\n", "\n"))
        header = re.match(
            r"^---[ \t]*\r?\n.*?\r?\n---[ \t]*(?:\r?\n|$)", raw.removeprefix(bom), re.DOTALL
        )
        body = raw[len(bom) + header.end() :] if header else raw.removeprefix(bom)
        if not isinstance(meta, dict) or (not header and body.startswith("---")):
            raise ValueError("无效的实体元数据")
    else:
        meta = {
            "id": uid,
            "type": item["type"],
            "name": item["name"],
            "aliases": [],
            "status": "active",
            "disclosure_scope": item["disclosure_scope"],
            "graph": {"relationships": []},
            "auto_curated": True,
        }
        body = "# " + item["name"]
    aliases = meta.get("aliases") or []
    if not isinstance(aliases, list):
        aliases = [aliases]
    else:
        aliases = list(aliases)
    changed = False
    for value in item.get("aliases", []):
        if value.casefold() not in {str(a).casefold() for a in aliases}:
            aliases.append(value)
            meta["aliases"] = aliases
            changed = True
    added = 0
    if edges:
        graph = meta.setdefault("graph", {})
        if not isinstance(graph, dict) or not isinstance(graph.get("relationships", []), list):
            raise ValueError("无效的关系字段")
        # Do not mutate other fields sharing a YAML anchor with this collection.
        graph = meta["graph"] = dict(graph)
        relationships = graph["relationships"] = list(graph.get("relationships", []))
        known = {
            (r.get("predicate"), resolve(r.get("object", "")))
            for r in relationships
            if isinstance(r, dict)
        }
        for obj, edge in edges:
            key = edge["predicate"], obj
            if key not in known:
                relationships.append(edge)
                known.add(key)
                added += 1
    new_body = _merge_block(body, item, eol)
    if raw is not None and not (changed or added or new_body != body):
        return raw, 0
    meta["updated"] = date.today().isoformat()
    header = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False).replace("\n", eol)
    if not raw and new_body == body:
        new_body += eol
    return f"{bom}---{eol}{header}---{eol}{new_body}", added


class GraphVaultWriter:
    def __init__(
        self, vault_path: Path, predicates: set[str], settings_home: Path, *, readonly_files=()
    ):
        self.home = settings_home
        self.root = validate_vault_path(vault_path, settings_home=settings_home, must_exist=True)
        self.predicates = predicates
        self.readonly = {p.expanduser().resolve() for p in readonly_files if p}

    def _read(self, rel):
        target = _target(self.root, rel)
        return target.read_bytes().decode("utf-8") if target.exists() else None

    def _save(self, rel, content, original):
        target = _target(self.root, rel)
        if target in self.readonly:
            raise ValueError("只读来源不可写入")
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self._read(rel) != original:
            raise ValueError("写入期间文件被修改")
        atomic_write_text(_target(self.root, rel), content)

    def _new_id(self, item, reserved):
        folder = FOLDERS_BY_TYPE[item["type"]]
        stem = (
            re.sub(r"[^\w.-]+", "-", item["slug"] or item["name"]).replace("..", "").strip(".-")[:64]
            or "entity"
        )
        uid = f"{folder}/{stem}"
        n = 0
        while uid.casefold() in reserved or _target(self.root, uid + ".md").exists():
            n += 1
            uid = f"{folder}/{stem[:55]}-{digest(item['name'], str(n))[:8]}"
        return uid

    def write(self, graph, result, status: CurationStatus):
        validate_vault_path(self.root, settings_home=self.home, must_exist=True)
        report = self._read(INSIGHTS)
        old_summary = self._read(SUMMARY)
        if old_summary is not None:
            previous = json.loads(old_summary)
            if (
                not isinstance(previous, dict)
                or not previous.get("run_id")
                or previous.get("model_slot") != "graph_model"
            ):
                raise ValueError("同名文件不是 TwinForge 梳理记录")
        status = status.model_copy(deep=True)
        status.summary = clean(result["summary"], 2000)
        status.model_used = clean(result["model_used"])
        status.agent_id = clean(result["agent_id"])
        status.warnings = list(result["warnings"])
        proposals = result["proposals"]
        names, paths, titles = defaultdict(set), {}, {}
        updates, edges = {}, defaultdict(list)
        for row in graph.rows("SELECT id,name,aliases_json,rel_path FROM entities"):
            uid = row["id"]
            paths[uid] = row["rel_path"]
            titles[uid] = row["name"]
            for label in [uid, row["name"], row["rel_path"][:-3], *json.loads(row["aliases_json"])]:
                names[label.casefold()].add(uid)
        indexed = set(paths)
        reserved = {uid.casefold() for uid in paths}

        def resolve(value):
            text = link(value)
            if text in paths:
                return text
            matches = names.get(text.casefold(), set())
            return next(iter(matches)) if len(matches) == 1 else None

        for item in proposals["entities"]:
            labels = [item["name"], *item["aliases"]]
            matches = set().union(*(names.get(label.casefold(), set()) for label in labels))
            if len(matches) > 1:
                status.warnings.append("多个实体匹配同一名称，已跳过")
                continue
            if matches:
                uid = matches.pop()
            else:
                uid = self._new_id(item, reserved)
                paths[uid] = uid + ".md"
                titles[uid] = item["name"]
                reserved.add(uid.casefold())
            for label in [uid, *labels]:
                names[label.casefold()].add(uid)
            updates[uid] = item

        for uid, rel in paths.items():
            names[Path(rel).stem.casefold()].add(uid)
        for row in proposals["relationships"]:
            subject, obj = resolve(row["subject"]), resolve(row["object"])
            if not subject or not obj or row["predicate"] not in self.predicates:
                status.warnings.append("关系未匹配唯一的图谱实体或谓词，已跳过")
                continue
            label = titles[obj] if resolve(titles[obj]) == obj else obj
            if clean(label, 160) != label:
                status.warnings.append("关系目标包含敏感或无效字符，已跳过")
                continue
            edge = {k: v for k, v in row.items() if k != "subject"}
            edge["object"] = f"[[{label}]]"
            edges[subject].append((obj, edge))
            updates.setdefault(subject, {})

        for uid, item in updates.items():
            rel = paths[uid]
            if _target(self.root, rel) in self.readonly:
                status.warnings.append("已跳过配置的只读来源")
                continue
            raw = self._read(rel)
            exists = raw is not None
            if exists != (uid in indexed):
                raise ValueError("实体文件已发生变化，请先重建索引")
            try:
                text, count = _render(raw, uid, item, edges[uid], resolve)
            except (ValueError, KeyError, yaml.YAMLError):
                status.warnings.append(f"已保留无法安全合并的页面 {clean(rel)}")
                continue
            if raw == text:
                continue
            self._save(rel, text, raw)
            status.relationships_added += count
            if exists:
                status.entities_updated += 1
            else:
                status.entities_created += 1
            status.written_files.append(clean(rel, 1024))

        status.insights_count = len(proposals["insights"])
        status.written_files.extend([INSIGHTS, SUMMARY])
        status.finished_at_ms = now_ms()
        status.duration_ms = status.finished_at_ms - status.started_at_ms
        status.status = "completed"
        when = (
            datetime.fromtimestamp(status.finished_at_ms / 1000)
            .astimezone()
            .isoformat(timespec="seconds")
        )
        lines = [
            "# 自动梳理洞察",
            "",
            f"{when} · {status.trigger} · {status.agent_id} · graph_model / {status.model_used}",
            "",
            status.summary,
            "",
        ]
        for insight in proposals["insights"]:
            lines.extend(
                [
                    f"## {insight['title']} · {insight['confidence']}",
                    insight["summary"],
                    "相关实体：" + "、".join(insight["related_entities"]),
                    "",
                ]
            )
        lines.extend(["## 本次写入", *("- " + f for f in status.written_files), ""])
        self._save(INSIGHTS, _replace_block(report or "", lines, "\n"), report)
        summary = {"schema_version": 1, "vault_path": str(self.root), **status.model_dump()}
        self._save(SUMMARY, json.dumps(summary, ensure_ascii=False, indent=2) + "\n", old_summary)
        return status
