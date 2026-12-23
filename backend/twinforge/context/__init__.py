"""Markdown is authoritative for graph data. Local message signals survive rebuilds."""

import json
import os
import re
import stat
from collections import defaultdict
from pathlib import Path

import yaml

from twinforge.config import GraphContextConfig, digest
from twinforge.context.external_sources import load_sources
from twinforge.context.graph_signals import retrieve_signals
from twinforge.context.ledger_extractor import RETENTION_MS, legacy_signals
from twinforge.context.sections import first, sections
from twinforge.context.style import habit_views, sanitize_style_text
from twinforge.context.workbench import build_workbench, relation_label, resolve_owner
from twinforge.privacy import redact, scopes
from twinforge.storage import Database, now_ms, pagination_meta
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
CREATE TABLE IF NOT EXISTS vault_meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS ledger_signals(
 id INTEGER PRIMARY KEY, dedup_key TEXT UNIQUE NOT NULL, connector_id TEXT NOT NULL,
 conv_hash TEXT NOT NULL, bucket TEXT NOT NULL CHECK(bucket IN ('todo','watch','done')),
 title TEXT NOT NULL, summary TEXT NOT NULL, tag TEXT NOT NULL, source_label TEXT NOT NULL,
 updated_at TEXT NOT NULL, updated_at_ms INTEGER NOT NULL, occurrences INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS ledger_signals_bucket ON ledger_signals(bucket,updated_at_ms DESC);
"""


def markdown(raw):
    match = re.match(r"^---[ \t]*\n(.*?)\n---[ \t]*(?:\n|$)", raw, re.DOTALL)
    if not match:
        return {}, raw
    return yaml.safe_load(match[1]) or {}, raw[match.end() :]


def link(value):
    # Unquoted YAML wikilinks can be parsed as nested sequences.
    seen = set()
    while isinstance(value, list) and len(value) == 1:
        if id(value) in seen:
            return ""
        seen.add(id(value))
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


def _owner_ref(path):
    limit = 256 * 1024
    try:
        if (
            path.is_symlink()
            or not path.is_file()
            or not path.resolve().is_relative_to(path.parent.resolve())
        ):
            return ""
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                return ""
            raw = f.read(limit + 1)
        if len(raw) > limit:
            return ""
        meta, body = markdown(raw.decode("utf-8-sig").replace("\r\n", "\n"))
        values = [
            link(meta[k])
            for k in ("owner", "center_person", "center_entity", "owner_id", "owner_slug")
            if isinstance(meta, dict) and meta.get(k)
        ]
        # Prefer frontmatter, then explicit links. Plain prose after 是/为 is not an ID.
        plain = []
        for separator, value in re.findall(
            r"^[ \t]*(?:[-*+][ \t]*)?(?:\*\*)?(?:中心人物|中心页|本人页|本人|核心人物|图谱主体|Owner)"
            r"(?:\*\*)?[ \t]*([：:为是])[ \t]*([^\n]+)",
            body,
            re.IGNORECASE | re.MULTILINE,
        ):
            wiki = re.search(r"\[\[([^\]]+)\]\]", value)
            if wiki:
                values.append(link(wiki[1]))
            elif separator in "：:":
                plain.append(link(re.split(r"[\s,，。;；（(]", value.strip(" *`\"'"))[0]))
        for ref in values + plain:
            if ref and Path(ref).name.lower() not in ("xxx", "姓名", "你的名字", "示例", "placeholder"):
                return redact(ref[:256])
    except (OSError, ValueError, RuntimeError, yaml.YAMLError):
        pass
    return ""


def public(row):
    item = dict(row)
    item["aliases"] = json.loads(item.pop("aliases_json"))
    return item


class ContextEngine(Database):
    def __init__(self, path, vault_path, predicates=(), *, config=None, settings_home=None):
        super().__init__(path, SCHEMA)
        self.root = Path(vault_path)
        self.predicates = set(PREDICATES).union(predicates, {"朋友", "协同方"})
        self.config = config or GraphContextConfig()
        self.settings_home = (
            settings_home or Path(os.getenv("TWINFORGE_HOME", "~/.twinforge")).expanduser()
        )

    def rebuild_index(self):
        if not self.root.is_dir():
            raise ValueError("图谱根目录不存在")
        aliases = defaultdict(set)
        pages = {}
        metadata = {
            "index_owner_ref": _owner_ref(self.root / "index.md"),
            "format_owner_ref": _owner_ref(self.root / "FORMAT.md"),
        }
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
                    name = str(meta.get("name") or meta.get("title") or path.stem)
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
                        str(
                            meta.get("updated")
                            or meta.get("updated_date")
                            or meta.get("updated_at")
                            or ""
                        ),
                        redact(body.strip()),
                        str(scope),
                    )
                    pages[uid] = (row, alt, edges)
                    if meta.get("is_owner") is True or str(meta.get("role", "")).lower() == "owner":
                        metadata["owner_marker:" + uid] = "1"
                    for alias in [uid, rel[:-3], name, path.stem, *alt]:
                        aliases[alias.lower()].add(uid)
                except (yaml.YAMLError, ValueError, AttributeError, TypeError):
                    warnings.append(rel)
        count = 0
        with self.connect(write=True) as db:
            for table in ("relationships", "entities_fts", "entities", "profile", "vault_meta"):
                db.execute(f"DELETE FROM {table}")
            db.executemany("INSERT INTO vault_meta VALUES(?,?)", metadata.items())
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
                if (
                    p.is_file()
                    and not p.is_symlink()
                    and not p.parent.is_symlink()
                    and p.resolve().is_relative_to(self.root)
                ):
                    db.execute("INSERT INTO profile VALUES(?,?)", (label, redact(p.read_text()[:8192])))
        return {"entities": len(pages), "relationships": count, "warnings": sorted(set(warnings))}

    def graph(self):
        return {
            "entities": [public(r) for r in self.rows("SELECT * FROM entities ORDER BY type,name")],
            "relationships": self.rows("SELECT * FROM relationships"),
            "predicates": sorted(self.predicates),
        }

    def record_ledger_signal(self, signal):
        if not self.config.extract_ledger_from_messages:
            return
        with self.connect(write=True) as db:
            db.execute(
                """INSERT INTO ledger_signals
                 (dedup_key,connector_id,conv_hash,bucket,title,summary,tag,source_label,updated_at,updated_at_ms)
                 VALUES (:dedup_key,:connector_id,:conv_hash,:bucket,:title,:summary,:tag,:source_label,:updated_at,:updated_at_ms)
                 ON CONFLICT(dedup_key) DO UPDATE SET
                  summary=CASE WHEN excluded.updated_at_ms>=updated_at_ms THEN excluded.summary ELSE summary END,
                  updated_at=max(updated_at,excluded.updated_at), updated_at_ms=max(updated_at_ms,excluded.updated_at_ms),
                  occurrences=occurrences+1""",
                signal,
            )
            db.execute("DELETE FROM ledger_signals WHERE updated_at_ms<?", (now_ms() - RETENTION_MS,))
            db.execute(
                """DELETE FROM ledger_signals WHERE id IN
                          (SELECT id FROM ledger_signals WHERE bucket=? ORDER BY updated_at_ms DESC,id DESC LIMIT -1 OFFSET 60)""",
                (signal["bucket"],),
            )

    def list_ledger_signals(self):
        return self.rows(
            "SELECT * FROM ledger_signals WHERE updated_at_ms>=? ORDER BY updated_at_ms DESC,id DESC",
            (now_ms() - RETENTION_MS,),
        )

    def workbench(self, audit=None, *, full_ledger=False):
        # Keep the Markdown reads on one snapshot even if a rebuild commits mid-request.
        config = self.config
        with self.connect() as db:
            db.execute("BEGIN")
            entities = [public(row) for row in db.execute("SELECT * FROM entities ORDER BY name,id")]
            edges = [dict(row) for row in db.execute("SELECT * FROM relationships ORDER BY as_of DESC")]
            profile = dict(db.execute("SELECT name,content FROM profile"))
            meta = dict(db.execute("SELECT key,value FROM vault_meta"))
        external = load_sources(config, self.settings_home)
        recent = []
        if config.extract_ledger_from_messages:
            recent = self.list_ledger_signals()
            if audit:
                recent.extend(legacy_signals(audit))
        return build_workbench(
            entities, edges, profile, meta, config, external, recent, full_ledger=full_ledger
        )

    def ledger_page(self, bucket, *, page, page_size, audit=None):
        board = self.workbench(audit, full_ledger=True)
        meta, ledger = board["ledger_meta"], board["ledger"]
        items = ledger[bucket]
        offset = (page - 1) * page_size
        return {
            "bucket": bucket,
            "items": items[offset : offset + page_size],
            **pagination_meta(len(items), page=page, page_size=page_size, offset=offset),
            "bucket_totals": meta["bucket_totals"],
            "sources": meta["sources"],
            "updated_at": ledger["updated_at"],
        }

    def _owner(self, db):
        people = [
            public(row)
            for row in db.execute(
                "SELECT id,rel_path,name,type,aliases_json FROM entities WHERE type IN ('person','people','owner')"
            )
        ]
        meta = dict(db.execute("SELECT key,value FROM vault_meta"))
        return resolve_owner(people, meta, self.config.owner_entity_id)["owner_id"]

    def resolve_owner_style(self, *, zone="owner_self"):
        with self.connect() as db:
            db.execute("BEGIN")
            _, style = self._owner_and_style(db, zone)
            return style.get("summary", "")

    def _owner_and_style(self, db, zone):
        internal = zone in ("owner_self", "internal_dm", "internal_group")
        if not internal and zone != "external":
            return "", {}
        sources = load_sources(
            self.config,
            self.settings_home,
            include_ledger=False,
            external_reply_vault=None if internal else self.root,
        )
        if not internal:
            # Graph style sections can include private names, examples and facts.
            # Only the configured files' sanitized expression preferences are shared.
            _, style = habit_views({}, None, (), sources)
            return "", style

        owner = self._owner(db)
        allowed = scopes(zone)
        row = db.execute(
            "SELECT * FROM entities WHERE id=? AND scope IN (?,?,?)", (owner, *allowed)
        ).fetchone()
        pages = db.execute(
            """SELECT name,rel_path,body,updated_date FROM entities
             WHERE scope IN (?,?,?) AND (rel_path LIKE 'knowledge/%' OR rel_path LIKE 'topics/%')
             ORDER BY name,id""",
            allowed,
        )
        profile = dict(db.execute("SELECT name,content FROM profile"))
        _, style = habit_views(profile, row, pages, sources)
        return owner, style

    def retrieve_reply_context(
        self,
        query,
        sender_name="",
        *,
        sender_id="",
        history_text="",
        zone="owner_self",
        conversation_type="dm",
        knowledge=(),
        max_tokens=4000,
    ):
        """Read both tracks from the same graph snapshot, with separate disclosure limits."""
        with self.connect() as db:
            db.execute("BEGIN")
            owner, style = self._owner_and_style(db, zone)
            return retrieve_signals(
                db,
                query,
                sender_name,
                sender_id=sender_id,
                history_text=history_text,
                zone=zone,
                conversation_type=conversation_type,
                knowledge=knowledge,
                max_tokens=max_tokens,
                owner=owner,
                style=style,
            )

    def resolve_sender_context(self, sender_name, *, zone, conversation_type):
        mode = "群聊" if conversation_type == "group" else "单聊"
        external = zone not in ("owner_self", "internal_dm", "internal_group")
        scene = "对话场景：" + ("外部" if external else "内部") + mode
        if external:
            scene += "，自然得体，简洁直接，不透露内部信息。"
        if not sender_name:
            return scene
        with self.connect() as db:
            db.execute("BEGIN")
            rows = list(
                db.execute(
                    """SELECT * FROM entities WHERE type IN ('people','person','owner')
                AND scope IN (?,?,?) AND (name=? OR id=? OR EXISTS
                (SELECT 1 FROM json_each(aliases_json) WHERE value=?)) LIMIT 2""",
                    (*scopes(zone), sender_name, sender_name, sender_name),
                )
            )
            if len(rows) != 1:
                return scene
            page = public(rows[0])
            fields = [scene, "姓名：" + page["name"]]
            if not external:
                if page["aliases"]:
                    fields.append("常用称呼：" + "、".join(page["aliases"][:3]))
                owner = self._owner(db)
                edges = db.execute(
                    """SELECT r.* FROM relationships r JOIN entities e ON e.id=?
                      WHERE e.scope IN (?,?,?) AND ((subject_id=? AND object_id=?)
                      OR (subject_id=? AND object_id=?)) ORDER BY as_of DESC""",
                    (owner, *scopes(zone), owner, page["id"], page["id"], owner),
                )
                label = relation_label(edges, owner)
                fields.extend(
                    [
                        "关系：" + label,
                        "尊重得体，直奔主题，不卑不亢。"
                        if label in ("上级", "客户")
                        else "熟人日常口吻，不默认用「您」「您好」。",
                    ]
                )
                notes = sections(page["body"])
                background = [
                    first(notes, *labels)
                    for labels in (
                        ("职位", "职责"),
                        ("称呼", "称呼/语气", "表达风格"),
                        ("主人对该人的总结",),
                        ("与主人的往来事实",),
                    )
                ]
                fields.append(sanitize_style_text("\n".join(background), max_chars=120))
        return sanitize_style_text("\n".join(fields), max_chars=300)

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

    def assemble_context(
        self, q, sender="", max_tokens=4000, zone="owner_self", knowledge=(), *, separate_style=False
    ):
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
                if separate_style and p["name"] == "style":
                    continue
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
