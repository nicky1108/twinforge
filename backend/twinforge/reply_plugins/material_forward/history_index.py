"""Explicit, bounded imports of owner-authored metadata. No bodies, URLs or files."""

import re
import sqlite3
from contextlib import closing

from twinforge.config import digest
from twinforge.storage import Database, now_ms
from twinforge.storage.fts import expression, terms

from ..policy import REFERENCE_PATTERN, Mode, account_scope
from .intent import restricted

DAY_MS = 86_400_000
_SCHEMA = """
CREATE TABLE IF NOT EXISTS materials(
 id INTEGER PRIMARY KEY, account_scope TEXT NOT NULL, conversation_hash TEXT NOT NULL,
 source_hash TEXT NOT NULL, title TEXT NOT NULL, kind TEXT NOT NULL,
 version TEXT NOT NULL, sent_at_ms INTEGER NOT NULL, target_id TEXT NOT NULL DEFAULT '',
 UNIQUE(account_scope,conversation_hash,source_hash)
);
CREATE VIRTUAL TABLE IF NOT EXISTS materials_fts USING fts5(title);
CREATE TRIGGER IF NOT EXISTS remove_terms AFTER DELETE ON materials BEGIN
 DELETE FROM materials_fts WHERE rowid=old.id;
END;
"""


def search_history(audit, account, days, query, conversation_id):
    """Read the existing index without creating a database or running schema setup."""
    path = audit.folder / "sent_materials.db"
    match = expression(query)
    if not account or not match or not path.is_file() or path.is_symlink():
        return []
    try:
        with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute(
                """SELECT m.* FROM materials_fts f JOIN materials m ON m.id=f.rowid
                WHERE materials_fts MATCH ? AND account_scope=? AND conversation_hash=? AND sent_at_ms>=?
                ORDER BY rank, sent_at_ms DESC LIMIT 30""",
                (match, account, audit.hash(conversation_id), now_ms() - days * DAY_MS),
            )
            # Read-only lookups may precede the first writable open of a legacy index.
            return [{"target_id": "", **row} for row in rows]
    except sqlite3.Error:
        return []


class SentMaterialIndex(Database):
    def __init__(self, audit, account_scope, backfill_days=30):
        if not account_scope or not 1 <= backfill_days <= 30:
            raise ValueError("需要已核验的账号与有效回溯范围")
        self.audit = audit
        self.account = account_scope
        self.days = backfill_days
        super().__init__(audit.folder / "sent_materials.db", _SCHEMA)
        with self.connect(write=True) as db:
            columns = {row["name"] for row in db.execute("PRAGMA table_info(materials)")}
            if "target_id" not in columns:
                db.execute("ALTER TABLE materials ADD COLUMN target_id TEXT NOT NULL DEFAULT ''")

    def sync(self, rows, *, owner_open_id, conversation_id, opt_in=False):
        if opt_in is not True or not owner_open_id or not conversation_id:
            raise ValueError("同步需要本人明确授权账号与会话")
        conv = self.audit.hash(conversation_id)
        now = now_ms()
        since = now - self.days * DAY_MS
        automated, uncertain = self.audit.actions.history_exclusions(self.account, conv, since)
        records = {}
        for row in rows:
            if not isinstance(row, dict) or row.get("senderOpenDingTalkId") != owner_open_id:
                continue
            if row.get("conversationId") != conversation_id or not row.get("messageId"):
                continue
            mid = str(row["messageId"])
            if not re.fullmatch(REFERENCE_PATTERN, mid):
                continue
            source = self.audit.hash(digest("history", conversation_id, mid))
            if row.get("recalled") or row.get("deleted"):
                records[source] = None
                continue
            sent = row.get("sentAtMs")
            if type(sent) is not int or not since <= sent <= now:
                continue
            kind = {"file": "forward_message", "doc_link": "doc_link"}.get(str(row.get("msgType")))
            title = row.get("fileName") if kind == "forward_message" else row.get("docTitle")
            version = row.get("version", "")
            if (
                not kind
                or not isinstance(title, str)
                or not title.strip()
                or len(title) > 160
                or restricted(title)
                or re.search(r"[\\/:?\x00-\x1f]", title)
                or not isinstance(version, str)
                or not re.fullmatch(r"[\w.-]{0,32}", version)
                or restricted(version)
                or row.get("isTwinForge")
                or row.get("isBot")
                or self.audit.hash(mid) in automated
                or any(-5000 <= sent - ts <= 60_000 for ts in uncertain)
            ):
                continue
            records[source] = (title.strip(), kind, version, sent, mid)
        with self.connect(write=True) as db:
            db.execute(
                "DELETE FROM materials WHERE account_scope=? AND sent_at_ms<?", (self.account, since)
            )
            for source, record in records.items():
                db.execute(
                    "DELETE FROM materials WHERE account_scope=? AND conversation_hash=? AND source_hash=?",
                    (self.account, conv, source),
                )
                if record:
                    result = db.execute(
                        """INSERT INTO materials
                           (account_scope,conversation_hash,source_hash,title,kind,version,sent_at_ms,target_id)
                           VALUES(?,?,?,?,?,?,?,?)""",
                        (self.account, conv, source, *record),
                    )
                    db.execute(
                        "INSERT INTO materials_fts(rowid,title) VALUES(?,?)",
                        (result.lastrowid, " ".join(terms(record[0]))),
                    )
        return sum(r is not None for r in records.values())

    def search(self, query, conversation_id):
        return search_history(self.audit, self.account, self.days, query, conversation_id)

    def stats(self):
        return self.rows(
            """SELECT count(*) total,max(sent_at_ms) latest_at_ms FROM materials
                         WHERE account_scope=? AND sent_at_ms>=?""",
            (self.account, now_ms() - self.days * DAY_MS),
        )[0]

    def clear(self):
        with self.connect(write=True) as db:
            return db.execute("DELETE FROM materials WHERE account_scope=?", (self.account,)).rowcount


async def sync_conversation(runtime, conversation_id):
    """Explicit single-conversation pull. Do not trust the search filters alone."""
    ws, audit = runtime.ws, runtime.audit
    engine = runtime.scheduler.plugins
    generation = engine.history_generation if engine else None
    account = account_scope(ws, audit)
    owner = ws.dingtalk.get("owner_id")
    conn = runtime.connectors.get("dingtalk")
    history = ws.reply_plugins.material_forward.options.history

    def authorized():
        config = ws.reply_plugins.material_forward
        scope = config.scopes.get("dingtalk")
        conv = audit.hash(conversation_id)
        policy = ws.orchestration
        return (
            engine
            and not engine.stopped
            and engine is runtime.scheduler.plugins
            and generation == engine.history_generation
            and history.enabled
            and config.enabled
            and config.mode != Mode.DRY_RUN
            and ws.dingtalk.internal
            and ws.dingtalk.enabled
            and conn.connected
            and ws.dingtalk.mode == "dws"
            and account
            and account_scope(ws, audit) == account
            and scope
            and scope.enabled
            and (scope.internal_dm != "deny" or scope.internal_group != "deny")
            and conv not in policy.blocked_conversation_hashes
            and (not policy.allowed_conversation_hashes or conv in policy.allowed_conversation_hashes)
        )

    if not authorized() or not re.fullmatch(r"[\w@+][\w@+.-]{0,255}", owner):
        raise ValueError("请先启用材料历史并核验账号与会话权限")
    end = now_ms()
    try:
        rows = await conn.sent_material_metadata(
            conversation_id, owner, end - history.backfill_days * DAY_MS, end
        )
    except (RuntimeError, OSError, ValueError):
        raise ValueError("未能完整获取材料元数据") from None
    if not authorized():
        raise ValueError("账号或权限发生变化")
    return SentMaterialIndex(audit, account, history.backfill_days).sync(
        rows, owner_open_id=owner, conversation_id=conversation_id, opt_in=True
    )
