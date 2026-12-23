from __future__ import annotations

import hashlib
import itertools
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pathspec import GitIgnoreSpec
from pydantic import Field

from twinforge.config import Config, Slug, digest
from twinforge.privacy import PRIVATE_CONFIG_FILES, redact, scopes
from twinforge.storage import Database, now_ms
from twinforge.storage.fts import expression, terms

from .ec_client import ECContextService as ECContextService
from .ec_oauth import ECOAuthManager as ECOAuthManager
from .enterprise_context import probe_enterprise_context_status as probe_enterprise_context_status
from .guard import is_sensitive_hr_topic as is_sensitive_hr_topic
from .live_space import LiveKnowledgeService as LiveKnowledgeService

Scope = Literal["owner_only", "workspace_internal", "external_safe"]
EXTENSIONS = {
    ".md",
    ".mdx",
    ".txt",
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".json",
    ".yaml",
    ".yml",
    ".rst",
    ".csv",
    ".go",
    ".rs",
    ".toml",
}
EXCLUDED = {"node_modules", "dist", "build", "out", "target", "__pycache__", "web_static", "vendor"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS sources(
 id TEXT PRIMARY KEY,name TEXT,path TEXT UNIQUE,disclosure_scope TEXT,last_sync INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS source_sync_state(
 source_id TEXT REFERENCES sources(id) ON DELETE CASCADE,doc_uri TEXT,content_hash TEXT,
 updated_at_ms INTEGER, PRIMARY KEY(source_id,doc_uri)
);
CREATE TABLE IF NOT EXISTS chunks(
 chunk_id TEXT PRIMARY KEY,source_id TEXT,doc_uri TEXT,title TEXT,section_path TEXT,
 position INTEGER,offset INTEGER,content TEXT, FOREIGN KEY(source_id,doc_uri)
 REFERENCES source_sync_state(source_id,doc_uri) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS by_doc ON chunks(source_id,doc_uri);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(chunk_id UNINDEXED,title,content);
CREATE TRIGGER IF NOT EXISTS clean AFTER DELETE ON chunks BEGIN
 DELETE FROM chunks_fts WHERE rowid=old.rowid;
END;
"""


class KnowledgeSource(Config):
    id: Slug = Field(default_factory=lambda: uuid4().hex)
    name: str = Field("", max_length=120)
    path: str = Field(min_length=1)
    disclosure_scope: Scope = "owner_only"


@dataclass
class OnlineAdapter:
    kind: str

    def health_check(self):
        return {"type": self.kind, "available": False, "status": "待接入"}

    async def list_changes(self, cursor=None):
        raise NotImplementedError(self.kind)

    async def fetch_document(self, uri):
        raise NotImplementedError(self.kind)

    async def live_search(self, query):
        raise NotImplementedError(self.kind)


ONLINE = {k: OnlineAdapter(k) for k in ("dingtalk_doc", "feishu_doc", "web_page", "note")}


def documents(path, extensions=EXTENSIONS):
    if path.is_file():
        if path.suffix.lower() in extensions and not path.name.startswith("."):
            yield path
        return
    rules = []
    for folder, dirs, files in os.walk(path):
        base = Path(folder)
        rules = [(p, spec) for p, spec in rules if base.is_relative_to(p)]
        ignore = base / ".gitignore"
        if ignore.is_file() and not ignore.is_symlink():
            rules.append(
                (base, GitIgnoreSpec.from_lines(ignore.read_text(errors="ignore").splitlines()))
            )

        def accepted(name, directory=False, base=base, rules=rules):
            target = base / name
            if name.startswith(".") or target.is_symlink() or name in EXCLUDED:
                return False
            return not any(
                spec.match_file(target.relative_to(p).as_posix() + ("/" if directory else ""))
                for p, spec in rules
            )

        dirs[:] = [d for d in dirs if accepted(d, True)]
        for file in sorted(files):
            if accepted(file) and Path(file).suffix.lower() in extensions:
                yield base / file


def split(text, size=700, overlap=100):
    marks = list(re.finditer(r"(?m)^(?:#{1,3} |(?:async )?(?:def|class|function) )(.{1,100})", text))
    bounds = [(0, "")] + [(m.start(), m[1].strip()) for m in marks] + [(len(text), "")]
    for (start, title), (end, _) in itertools.pairwise(bounds):
        while start < end:
            piece = text[start : min(start + size, end)]
            if piece.strip():
                yield start, title, piece
            if start + size >= end:
                break
            start += size - overlap


class KnowledgeIndex(Database):
    def __init__(self, path, *, plugins=None):
        super().__init__(path, SCHEMA)
        self.plugins = plugins

    def list(self):
        return self.rows("""SELECT s.*, count(distinct c.doc_uri) files,count(c.chunk_id) chunks
            FROM sources s LEFT JOIN chunks c ON c.source_id=s.id GROUP BY s.id ORDER BY s.rowid""")

    def register(self, source: KnowledgeSource):
        path = Path(source.path).expanduser().resolve()
        if not (
            path.is_dir()
            or (path.is_file() and path.suffix.lower() in EXTENSIONS and not path.name.startswith("."))
        ):
            raise ValueError("找不到目录或文件类型不支持")
        with self.connect(write=True) as db:
            db.execute(
                "INSERT INTO sources(id,name,path,disclosure_scope) VALUES(?,?,?,?)",
                (source.id, source.name.strip() or path.name, str(path), source.disclosure_scope),
            )
        return source.id

    def remove(self, uid):
        with self.connect(write=True) as db:
            if not db.execute("DELETE FROM sources WHERE id=?", (uid,)).rowcount:
                raise ValueError("未知知识源")

    def set_scope(self, uid, scope):
        with self.connect(write=True) as db:
            if not db.execute(
                "UPDATE sources SET disclosure_scope=? WHERE id=?", (scope, uid)
            ).rowcount:
                raise ValueError("未知知识源")

    def sync(self, uid):
        start = time.monotonic()
        changed = skipped = 0
        with self.connect(write=True) as db:
            source = db.execute("SELECT * FROM sources WHERE id=?", (uid,)).fetchone()
            if not source:
                raise ValueError("未知知识源")
            root = Path(source["path"])
            old = dict(
                db.execute(
                    "SELECT doc_uri,content_hash FROM source_sync_state WHERE source_id=?", (uid,)
                )
            )
            if root.is_symlink():
                raise ValueError("知识源路径已变化")
            extensions = EXTENSIONS
            if self.plugins and self.plugins().material_forward.enabled:
                # Extend an explicit source sync with filenames only. Binary
                # content never enters the chunk index or an agent prompt.
                extensions = extensions | {".pdf", ".ppt", ".pptx", ".doc", ".docx", ".xls", ".xlsx"}
                db.execute("""CREATE TABLE IF NOT EXISTS material_catalog(
                    source_id TEXT REFERENCES sources(id) ON DELETE CASCADE,
                    doc_uri TEXT,title TEXT,size INTEGER,modified INTEGER)""")
                db.execute("DELETE FROM material_catalog WHERE source_id=?", (uid,))
            for path in documents(root, extensions):
                if path.suffix.lower() not in EXTENSIONS:
                    stat = path.stat()
                    db.execute(
                        "INSERT INTO material_catalog VALUES(?,?,?,?,?)",
                        (uid, str(path), redact(path.name), stat.st_size, stat.st_mtime_ns),
                    )
                    continue
                if path.name.casefold() in PRIVATE_CONFIG_FILES or (
                    path.name == "workspace.yaml" and path.parent.parent.name == "workspaces"
                ):
                    continue
                if path.is_symlink() or not path.is_file() or path.stat().st_size > 8 * 1024 * 1024:
                    continue
                uri = str(path)
                data = path.read_bytes()
                if b"\0" in data:
                    continue
                sha = hashlib.sha256(data).hexdigest()
                if sha == old.get(uri):
                    old.pop(uri)
                    skipped += 1
                    continue
                try:
                    text = redact(data.decode("utf-8-sig"))
                except UnicodeDecodeError:
                    continue
                old.pop(uri, None)
                db.execute("DELETE FROM source_sync_state WHERE source_id=? AND doc_uri=?", (uid, uri))
                db.execute("INSERT INTO source_sync_state VALUES(?,?,?,?)", (uid, uri, sha, now_ms()))
                for n, (offset, section, piece) in enumerate(split(text)):
                    key = digest(uid, uri, str(n), sha)
                    row = db.execute(
                        "INSERT INTO chunks VALUES(?,?,?,?,?,?,?,?)",
                        (key, uid, uri, path.name, section, n, offset, piece),
                    )
                    db.execute(
                        "INSERT INTO chunks_fts(rowid,chunk_id,title,content) VALUES(?,?,?,?)",
                        (
                            row.lastrowid,
                            key,
                            " ".join(terms(path.name + " " + section)),
                            " ".join(terms(piece)),
                        ),
                    )
                changed += 1
            db.executemany(
                "DELETE FROM source_sync_state WHERE source_id=? AND doc_uri=?", [(uid, p) for p in old]
            )
            db.execute("UPDATE sources SET last_sync=? WHERE id=?", (now_ms(), uid))
        return {
            "changed": changed,
            "skipped": skipped,
            "deleted": len(old),
            "duration_ms": int((time.monotonic() - start) * 1000),
        }

    def search(self, q, zone="owner_self", limit=10):
        match = expression(q)
        if not match:
            return []
        rows = self.rows(
            """SELECT c.*, s.disclosure_scope,s.name AS source_name,st.updated_at_ms
            FROM chunks_fts f JOIN chunks c ON c.rowid=f.rowid
            JOIN sources s ON s.id=c.source_id JOIN source_sync_state st
            ON st.source_id=c.source_id AND st.doc_uri=c.doc_uri
            WHERE chunks_fts MATCH ? AND s.disclosure_scope IN (?,?,?)
            ORDER BY bm25(chunks_fts,0,3,1), c.chunk_id LIMIT ?""",
            (match, *scopes(zone), limit),
        )
        for row in rows:
            text = row.pop("content")
            index = text.lower().find(q.lower())
            if index < 0:
                index = next((i for t in terms(q, True) if (i := text.lower().find(t)) >= 0), 0)
            left = max(0, index - 70)
            row["snippet"] = text[left : left + 260]
            row["snippet_offset"] = left + row["offset"]
            row["canonical_uri"] = Path(row["doc_uri"]).as_uri()
        return rows
