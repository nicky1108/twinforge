"""Markdown is authoritative. All graph tables can be discarded together."""

import json
import re
from collections import defaultdict
from pathlib import Path

import yaml

from twinforge.config import digest
from twinforge.context.workbench import build_workbench
from twinforge.privacy import redact
from twinforge.storage import Database
from twinforge.storage.fts import expression, terms

PREDICATES = (
    "认识",
    "同事",
    "上级",
    "下级",
    "客户",
    "合作",
    "同一部门",
    "同一项目",
    "参与",
    "源自",
    "涉及",
)
FOLDERS = ("people", "orgs", "projects", "topics", "knowledge", "sources")
SCHEMA = """
CREATE TABLE IF NOT EXISTS entities(
 id TEXT PRIMARY KEY,type TEXT,name TEXT,aliases_json TEXT,rel_path TEXT UNIQUE,
 status TEXT,content_hash TEXT,updated_date TEXT,body TEXT,scope TEXT
);
CREATE TABLE IF NOT EXISTS relationships(
 subject_id TEXT REFERENCES entities(id), predicate TEXT, object_id TEXT REFERENCES entities(id),
 evidence TEXT,confidence TEXT,status TEXT,verification TEXT,as_of TEXT,
 PRIMARY KEY(subject_id,predicate,object_id)
);
CREATE INDEX IF NOT EXISTS rel_target ON relationships(object_id);
CREATE VIRTUAL TABLE IF NOT EXISTS entities_fts USING fts5(id UNINDEXED, title, content);
CREATE TABLE IF NOT EXISTS profile(name TEXT PRIMARY KEY,content TEXT);
"""


def markdown(raw):
    match = re.match(r"^---[ \t]*\n(.*?)\n---[ \t]*(?:\n|$)", raw, re.DOTALL)
    if not match:
        return {}, raw
    return yaml.safe_load(match[1]) or {}, raw[match.end() :]


def link(value):
    # Unquoted YAML wikilinks can be parsed as nested sequences.
    while isinstance(value, list) and len(value) == 1:
        value = value[0]
    return (
        str(value)
        .strip()
        .removeprefix("[[")
        .removesuffix("]]")
        .split("|")[0]
        .split("#")[0]
        .removesuffix(".md")
        .strip()
    )


def public(row):
    item = dict(row)
    item["aliases"] = json.loads(item.pop("aliases_json"))
    return item


def scopes(zone):
    if zone == "owner_self":
        return ("owner_only", "workspace_internal", "external_safe")
    if zone in ("internal_dm", "internal_group"):
        return ("workspace_internal", "external_safe", None)
    return ("external_safe", None, None)


class ContextEngine(Database):
    def __init__(self, path, vault_path, predicates=()):
        super().__init__(path, SCHEMA)
        self.root = Path(vault_path)
        self.predicates = set(PREDICATES).union(predicates)

    def rebuild_index(self):
        if not self.root.is_dir():
            raise ValueError("图谱根目录不存在")
        aliases = defaultdict(set)
        pages = {}
        warnings = []
        for folder in FOLDERS:
            if (self.root / folder).is_symlink():
                continue
            for path in sorted((self.root / folder).rglob("*.md")):
                if (
                    path.is_symlink()
                    or not path.resolve().is_relative_to(self.root)
                    or not path.is_file()
                ):
                    continue
                rel = path.relative_to(self.root).as_posix()
                try:
                    raw = path.read_text(encoding="utf-8-sig")
                    meta, body = markdown(raw)
                    uid = str(meta.get("id") or rel[:-3])
                    name = str(meta.get("name") or path.stem)
                    alt = meta.get("aliases") or []
                    alt = [str(s) for s in (alt if isinstance(alt, list) else [alt])]
                    edges = (meta.get("graph") or {}).get("relationships") or []
                    if uid in pages or not isinstance(edges, list):
                        raise ValueError
                    scope = meta.get("disclosure_scope", "workspace_internal")
                    if scope not in scopes("owner_self"):
                        warnings.append(rel)
                        scope = "owner_only"
                    if meta.get("status") == "draft":
                        scope = "owner_only"
                    row = (
                        uid,
                        str(meta.get("type", folder)),
                        name,
                        json.dumps(alt, ensure_ascii=False),
                        rel,
                        str(meta.get("status", "active")),
                        digest(raw),
                        str(meta.get("updated", "")),
                        redact(body.strip()),
                        str(scope),
                    )
                    pages[uid] = (row, alt, edges)
                    for alias in [uid, rel[:-3], name, path.stem, *alt]:
                        aliases[alias.lower()].add(uid)
                except (yaml.YAMLError, ValueError, AttributeError, TypeError):
                    warnings.append(rel)
        count = 0
        with self.connect(write=True) as db:
            for table in ("relationships", "entities_fts", "entities", "profile"):
                db.execute(f"DELETE FROM {table}")
            for uid, (row, alt, _) in pages.items():
                db.execute("INSERT INTO entities VALUES(?,?,?,?,?,?,?,?,?,?)", row)
                db.execute(
                    "INSERT INTO entities_fts VALUES(?,?,?)",
                    (uid, " ".join(terms(" ".join([uid, row[2], *alt]))), " ".join(terms(row[8]))),
                )
            for uid, (row, _, edges) in pages.items():
                for edge in edges:
                    if not isinstance(edge, dict):
                        warnings.append(row[4])
                        continue
                    obj = link(edge.get("object", ""))
                    candidates = {obj} if obj in pages else aliases[obj.lower()]
                    pred = str(edge.get("predicate", ""))
                    if len(candidates) != 1 or pred not in self.predicates:
                        warnings.append(row[4])
                        continue
                    values = [
                        str(edge.get(key, ""))
                        for key in ("evidence", "confidence", "status", "verification", "as_of")
                    ]
                    if (
                        not all(values)
                        or values[1] not in ("high", "medium", "low")
                        or values[2] not in ("inferred", "confirmed")
                        or values[3] not in ("user_confirmed", "org_backed", "chat_backed", "inferred")
                    ):
                        warnings.append(row[4])
                        continue
                    count += db.execute(
                        "INSERT OR IGNORE INTO relationships VALUES(?,?,?,?,?,?,?,?)",
                        (uid, pred, next(iter(candidates)), *values),
                    ).rowcount
            for label in ("boundaries", "style", "habits", "ledger"):
                p = self.root / "profile" / f"{label}.md"
                if p.is_file() and p.resolve().is_relative_to(self.root):
                    db.execute("INSERT INTO profile VALUES(?,?)", (label, redact(p.read_text()[:8192])))
        return {"entities": len(pages), "relationships": count, "warnings": sorted(set(warnings))}

    def graph(self):
        return {
            "entities": [public(r) for r in self.rows("SELECT * FROM entities ORDER BY type,name")],
            "relationships": self.rows("SELECT * FROM relationships"),
            "predicates": sorted(self.predicates),
        }

    def workbench(self):
        # Keep all three reads on one snapshot even if a rebuild commits mid-request.
        with self.connect() as db:
            db.execute("BEGIN")
            entities = [public(row) for row in db.execute("SELECT * FROM entities ORDER BY name,id")]
            edges = [dict(row) for row in db.execute("SELECT * FROM relationships ORDER BY as_of DESC")]
            profile = dict(db.execute("SELECT name,content FROM profile"))
        return build_workbench(entities, edges, profile)

    def search(self, q, sender="", limit=20, zone="owner_self"):
        results = {}
        allowed = scopes(zone)
        if sender:
            for r in self.rows(
                """SELECT * FROM entities WHERE scope IN (?,?,?) AND
              (name=? OR id=? OR EXISTS(SELECT 1 FROM json_each(aliases_json) WHERE value=?))""",
                (*allowed, sender, sender, sender),
            ):
                results[r["id"]] = {**public(r), "score": 100}
        match = expression(q)
        if match:
            rows = self.rows(
                """SELECT e.* FROM entities_fts f JOIN entities e ON e.id=f.id
                WHERE entities_fts MATCH ? AND scope IN (?,?,?)
                ORDER BY bm25(entities_fts,0,8,1),e.id LIMIT ?""",
                (match, *allowed, limit),
            )
        elif not q.strip():
            rows = self.rows(
                "SELECT * FROM entities WHERE scope IN (?,?,?) ORDER BY id LIMIT ?", (*allowed, limit)
            )
        else:
            rows = []
        for i, r in enumerate(rows):
            entity = public(r)
            exact = any(alias and alias in q for alias in [entity["name"], *entity["aliases"]])
            results.setdefault(r["id"], {**entity, "score": (80 if exact else 40) - i / 10})
        return sorted(results.values(), key=lambda r: -r["score"])[:limit]

    def neighbors(self, uid, zone="owner_self"):
        return self.rows(
            """SELECT r.*,e.id,e.name,e.type,e.body FROM relationships r
          JOIN entities e ON e.id=CASE WHEN subject_id=? THEN object_id ELSE subject_id END
          JOIN entities src ON src.id=? WHERE (subject_id=? OR object_id=?)
          AND e.scope IN (?,?,?) AND src.scope IN (?,?,?)
          ORDER BY CASE verification WHEN 'user_confirmed' THEN 1 WHEN 'org_backed' THEN 2
               WHEN 'chat_backed' THEN 3 ELSE 4 END,as_of DESC,e.id""",
            (uid, uid, uid, uid, *scopes(zone), *scopes(zone)),
        )

    def assemble_context(self, q, sender="", max_tokens=4000, zone="owner_self", knowledge=()):
        """UTF-8 byte upper bound, including block delimiters. No network tokenizer."""
        remaining = max_tokens
        parts = []
        blocks = []
        budget = {
            "hot": min(800, max_tokens // 4),
            "graph": min(1400, max_tokens // 2 if knowledge else max_tokens),
            "knowledge": 1800,
        }

        def add(layer, uid, text):
            nonlocal remaining
            prefix = "\n" if parts else ""
            room = min(remaining, budget[layer]) - len(prefix)
            if room <= 0:
                return
            trimmed = text.encode()[:room].decode(errors="ignore")
            if not trimmed:
                return
            used = len((prefix + trimmed).encode())
            remaining -= used
            budget[layer] -= used
            blocks.append({"id": uid, "layer": layer, "text": trimmed})
            parts.append(trimmed)

        if zone in ("owner_self", "internal_dm", "internal_group"):
            for p in self.rows("SELECT * FROM profile ORDER BY rowid"):
                add("hot", p["name"], p["content"].strip())
        hits = self.search(q, sender, 6, zone) if q or sender else []
        seen = set()
        for page in hits:
            seen.add(page["id"])
            add("graph", page["id"], page["name"] + " · " + page["body"][:150])
        for page in hits:
            for n in self.neighbors(page["id"], zone)[:6]:
                if n["id"] in seen:
                    continue
                seen.add(n["id"])
                direction = "→" if page["id"] == n["subject_id"] else "←"
                add(
                    "graph",
                    n["id"],
                    f"{page['name']} {direction} {n['predicate']} {direction} {n['name']} · {n['body'][:80]}",
                )
        for chunk in knowledge:
            if chunk["disclosure_scope"] in scopes(zone):
                add("knowledge", chunk["chunk_id"], chunk["snippet"])
        return {
            "blocks": blocks,
            "text": "\n".join(parts),
            "tokens": max_tokens - remaining,
            "max_tokens": max_tokens,
        }
