import json
import os
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime
from functools import cached_property
from pathlib import Path

from twinforge.config import atomic_write, digest


def now_ms():
    return time.time_ns() // 1_000_000


class Database:
    """Short transactions, one connection per reader/writer (including worker threads)."""

    def __init__(self, path: Path, schema: str):
        self.path = path
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.touch(mode=0o600, exist_ok=True)
        path.chmod(0o600)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(schema)

    @contextmanager
    def connect(self, *, write=False):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                db.execute("PRAGMA foreign_keys=ON")
                if write:
                    db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()

    def rows(self, query, params=()):
        with self.connect() as db:
            return [dict(row) for row in db.execute(query, params)]


SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
 id INTEGER PRIMARY KEY, trace_id TEXT UNIQUE NOT NULL, event_hash TEXT NOT NULL,
 dedup_hash TEXT UNIQUE NOT NULL, workspace_id TEXT, connector_id TEXT,
 conv_hash TEXT NOT NULL, msg_hash TEXT NOT NULL, sender_hash TEXT NOT NULL,
 conv_type TEXT, trust_zone TEXT, event_kind TEXT, msg_kind TEXT,
 preview_text TEXT, media_meta_json TEXT, occurred_at_ms INTEGER, created_at_ms INTEGER,
 UNIQUE(connector_id,event_hash)
);
CREATE INDEX IF NOT EXISTS events_time ON events(created_at_ms DESC);
CREATE TABLE IF NOT EXISTS decisions (
 id INTEGER PRIMARY KEY, trace_id TEXT NOT NULL REFERENCES events(trace_id),
 batch_id TEXT, stage TEXT, outcome TEXT, reason_code TEXT, created_at_ms INTEGER
);
CREATE INDEX IF NOT EXISTS decisions_trace ON decisions(trace_id,id DESC);
CREATE TABLE IF NOT EXISTS outbound (
 id INTEGER PRIMARY KEY, trace_id TEXT NOT NULL REFERENCES events(trace_id),
 batch_id TEXT UNIQUE NOT NULL, idempotency_key TEXT UNIQUE NOT NULL,
 agent_profile TEXT, model_used TEXT, delivery_status TEXT, reply_preview TEXT,
 citations_json TEXT, latency_ms INTEGER, created_at_ms INTEGER
);
CREATE TABLE IF NOT EXISTS feedback (
 id INTEGER PRIMARY KEY, outbound_id INTEGER NOT NULL UNIQUE REFERENCES outbound(id),
 trace_id TEXT NOT NULL REFERENCES events(trace_id), rating TEXT, created_at_ms INTEGER
);
CREATE INDEX IF NOT EXISTS outbound_trace ON outbound(trace_id, id DESC);
CREATE INDEX IF NOT EXISTS outbound_batch ON outbound(batch_id);
CREATE INDEX IF NOT EXISTS feedback_trace ON feedback(trace_id, id DESC);
CREATE INDEX IF NOT EXISTS decisions_batch ON decisions(batch_id, id ASC);
CREATE TABLE IF NOT EXISTS outbound_fingerprints (
 id INTEGER PRIMARY KEY, idempotency_key TEXT UNIQUE NOT NULL, connector_id TEXT NOT NULL,
 conv_hash TEXT NOT NULL, remote_msg_hash TEXT, text_fp TEXT NOT NULL,
 sent_at_ms INTEGER NOT NULL, expires_at_ms INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS outbound_fp_conv
 ON outbound_fingerprints(connector_id,conv_hash,expires_at_ms);
CREATE INDEX IF NOT EXISTS outbound_fp_msg ON outbound_fingerprints(connector_id,remote_msg_hash);
CREATE INDEX IF NOT EXISTS outbound_fp_expiry ON outbound_fingerprints(expires_at_ms);
"""


AUDIT_TABLES = ("events", "decisions", "outbound", "feedback")
_PAGE_QUERIES = {
    "events": """SELECT e.*, d.outcome latest_outcome, d.stage latest_stage,
        d.reason_code latest_reason_code, d.batch_id latest_batch_id,
        d.meta_json, json_extract(d.meta_json, '$.agent_id') agent_id
        FROM events e LEFT JOIN decisions d ON d.id = (
          SELECT id FROM decisions WHERE trace_id=e.trace_id ORDER BY id DESC LIMIT 1
        ) ORDER BY e.id DESC""",
    "decisions": """SELECT d.*, json_extract(d.meta_json, '$.agent_id') agent_id, e.connector_id, e.conv_type, e.event_kind, e.media_meta_json
        FROM decisions d LEFT JOIN events e USING(trace_id) ORDER BY d.id DESC""",
    "outbound": """SELECT coalesce(o.connector_id, e.connector_id) connector_id, o.*, e.conv_type, e.event_kind
        FROM outbound o LEFT JOIN events e USING(trace_id) ORDER BY o.id DESC""",
    "feedback": """SELECT f.*, e.connector_id, e.conv_type, o.agent_profile,
        o.model_used, o.delivery_status, o.batch_id
        FROM feedback f LEFT JOIN events e USING(trace_id)
        LEFT JOIN outbound o ON o.id=f.outbound_id ORDER BY f.id DESC""",
}


def pagination_meta(total: int, *, page: int, page_size: int, offset: int) -> dict:
    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "limit": page_size,
        "offset": offset,
        "total_pages": (total + page_size - 1) // page_size,
        "has_more": offset + page_size < total,
    }


class Audit(Database):
    def __init__(self, folder: Path, salt: str, publish=lambda event: None):
        super().__init__(folder / "audit.db", SCHEMA)
        with self.connect(write=True) as db:
            for table, fields in {
                "events": ["media_meta_json"],
                "decisions": ["meta_json"],
                "outbound": ["connector_id", "agent_id", "rule_meta_json"],
            }.items():
                present = {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}
                for field in fields:
                    if field not in present:
                        db.execute(f"ALTER TABLE {table} ADD COLUMN {field} TEXT")
        self.salt = salt
        self.publish = publish
        self.folder = folder

    @cached_property
    def actions(self):
        from .outbound_actions import ActionStore

        return ActionStore(self)

    def hash(self, value):
        return digest(self.salt, value)

    def _reply_fp(self, connector_id, conversation_id, text):
        from twinforge.connectors.base import normalize_reply_text

        return self.hash(digest("reply_fp", connector_id, conversation_id, normalize_reply_text(text)))

    def register_outbound_fingerprint(self, idem, connector_id, conversation_id, text, sent_at_ms):
        with self.connect(write=True) as db:
            db.execute("DELETE FROM outbound_fingerprints WHERE expires_at_ms < ?", (now_ms(),))
            db.execute(
                """INSERT INTO outbound_fingerprints
                (idempotency_key,connector_id,conv_hash,text_fp,sent_at_ms,expires_at_ms)
                VALUES (?,?,?,?,?,?)""",
                (
                    idem,
                    connector_id,
                    self.hash(conversation_id),
                    self._reply_fp(connector_id, conversation_id, text),
                    sent_at_ms,
                    sent_at_ms + 86_400_000,
                ),
            )

    def bind_outbound_remote_id(self, idem, remote_message_id):
        with self.connect(write=True) as db:
            db.execute(
                """UPDATE outbound_fingerprints SET remote_msg_hash=?
                   WHERE idempotency_key=? AND remote_msg_hash IS NULL""",
                (self.hash(remote_message_id), idem),
            )

    def delete_outbound_fingerprint(self, idem):
        with self.connect(write=True) as db:
            db.execute("DELETE FROM outbound_fingerprints WHERE idempotency_key=?", (idem,))

    def match_action_uuid(self, event):
        # Some personal-mode events race the delivery receipt.
        remote = self.hash(event.message_id)
        with self.connect(write=True) as db:
            return bool(
                db.execute(
                    """UPDATE outbound_fingerprints SET remote_msg_hash=? WHERE idempotency_key=?
                   AND connector_id=? AND conv_hash=? AND expires_at_ms>=?
                   AND (remote_msg_hash IS NULL OR remote_msg_hash=?)""",
                    (
                        remote,
                        event.outbound_uuid,
                        event.connector_id,
                        self.hash(event.conversation_id),
                        now_ms(),
                        remote,
                    ),
                ).rowcount
            )

    def match_outbound_fingerprint(
        self, connector_id, conversation_id, message_id, text, occurred_at_ms, *, allow_text_claim=False
    ):
        if not message_id:
            return False
        now, remote = now_ms(), self.hash(message_id)
        with self.connect(write=allow_text_claim) as db:
            if db.execute(
                """SELECT 1 FROM outbound_fingerprints
                   WHERE connector_id=? AND remote_msg_hash=? AND expires_at_ms>=?""",
                (connector_id, remote, now),
            ).fetchone():
                return True
            if not allow_text_claim or not text:
                return False
            # Claim the oldest pending send once, even if the echo beats the receipt.
            # Allow 5s of clock skew, including dws createTime truncation to whole seconds.
            return bool(
                db.execute(
                    """UPDATE outbound_fingerprints SET remote_msg_hash=? WHERE id=(
                    SELECT id FROM outbound_fingerprints
                    WHERE connector_id=? AND conv_hash=? AND text_fp=? AND remote_msg_hash IS NULL
                      AND expires_at_ms>=? AND sent_at_ms BETWEEN ? AND ?
                    ORDER BY sent_at_ms ASC, id ASC LIMIT 1)""",
                    (
                        remote,
                        connector_id,
                        self.hash(conversation_id),
                        self._reply_fp(connector_id, conversation_id, text),
                        now,
                        occurred_at_ms - 30_000,
                        occurred_at_ms + 5_000,
                    ),
                ).rowcount
            )

    def _emit(self, table, record):
        data = {"type": table, **record}
        if table in ("events", "decisions") and record.get("meta_json"):
            meta = json.loads(record["meta_json"])
            data.update(connector_id=meta["connector_id"], agent_id=meta["agent_id"])
        self.publish(data)
        path = self.folder / datetime.now().strftime("audit-%Y%m%d-%H.jsonl")
        try:
            with os.fdopen(os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600), "a") as f:
                f.write(json.dumps(data, ensure_ascii=False) + "\n")
            atomic_write(self.folder / "dashboard-snapshot.json", json.dumps(self.counts()))
        except OSError:
            self.publish({"type": "backup_failed"})

    def _add(self, table, *, emit_meta=None, **fields):
        fields["created_at_ms"] = now_ms()
        with self.connect(write=True) as db:
            row = db.execute(
                f"INSERT INTO {table} ({','.join(fields)}) VALUES ({','.join('?' for _ in fields)}) ON CONFLICT DO NOTHING RETURNING *",
                tuple(fields.values()),
            ).fetchone()
        if row:
            if table != "outbound":  # Publish once, after the transport returns.
                record = dict(row)
                if emit_meta:
                    record["meta_json"] = json.dumps(emit_meta, ensure_ascii=False)
                self._emit(table, record)
            return row["id"]

    @staticmethod
    def _preview(e):
        preview = f"{len(e.text)} 字"
        if e.has_images:
            return (preview + " · " if e.text else "") + f"{len(e.image_blocks)} 张图片"
        return preview

    def inbound(self, e, *, meta=None):
        summary = json.dumps(e.media_summary()) if e.has_images else None
        return self._add(
            "events",
            emit_meta=meta,
            trace_id=e.trace_id,
            event_hash=self.hash(e.event_id),
            # The simulator can explicitly issue a new read signal for the same last message.
            dedup_hash=self.hash(
                digest(
                    e.connector_id,
                    e.conversation_id,
                    e.event_kind,
                    e.event_id
                    if e.platform == "simulator" and e.event_kind == "read_receipt"
                    else e.message_id,
                )
            ),
            workspace_id=e.workspace_id,
            connector_id=e.connector_id,
            conv_hash=self.hash(e.conversation_id),
            msg_hash=self.hash(e.message_id),
            sender_hash=self.hash(e.sender_id),
            conv_type=e.conversation_type,
            trust_zone=e.trust_zone,
            event_kind=e.event_kind,
            msg_kind=e.msg_kind,
            preview_text=self._preview(e),
            media_meta_json=summary,
            occurred_at_ms=e.occurred_at_ms,
        )

    def update_event_media(self, event):
        # The event projection never includes a provider ID, filesystem path or image data.
        summary = json.dumps(event.media_summary())
        preview = self._preview(event)
        with self.connect(write=True) as db:
            db.execute(
                "UPDATE events SET media_meta_json=?, preview_text=? WHERE trace_id=?",
                (summary, preview, event.trace_id),
            )
        self._emit(
            "event_media",
            {"trace_id": event.trace_id, "media_meta_json": summary, "preview_text": preview},
        )

    def decision(self, e, stage, outcome, reason, batch=None, *, meta=None):
        self._add(
            "decisions",
            trace_id=e.trace_id,
            batch_id=batch,
            stage=stage,
            outcome=outcome,
            reason_code=reason,
            meta_json=json.dumps(meta, ensure_ascii=False) if meta else None,
        )

    def reserve(self, event, batch, key, response, *, agent_id=None, meta=None):
        return self._add(
            "outbound",
            trace_id=event.trace_id,
            batch_id=batch,
            idempotency_key=key,
            connector_id=event.connector_id,
            agent_id=agent_id or response.backend,
            rule_meta_json=json.dumps(meta, ensure_ascii=False) if meta else None,
            agent_profile=response.backend,
            model_used=response.model_used,
            delivery_status="DELIVERY_UNKNOWN",
            reply_preview=f"{len(response.reply_text)} 字",
            latency_ms=response.latency_ms,
            citations_json=json.dumps([self.hash(c) for c in response.citations]),
        )

    def finish(self, key, status):
        with self.connect(write=True) as db:
            row = db.execute(
                "UPDATE outbound SET delivery_status=? WHERE idempotency_key=? RETURNING *",
                (status, key),
            ).fetchone()
        self._emit("outbound", dict(row))

    def rate(self, outbound_id, rating):
        with self.connect(write=True) as db:
            row = db.execute(
                """INSERT INTO feedback(outbound_id,trace_id,rating,created_at_ms)
              SELECT id,trace_id,?,? FROM outbound WHERE id=? AND delivery_status='SENT'
              ON CONFLICT(outbound_id) DO UPDATE SET rating=excluded.rating,created_at_ms=excluded.created_at_ms RETURNING *""",
                (rating, now_ms(), outbound_id),
            ).fetchone()
        if not row:
            raise ValueError("未找到已投递的回复")
        self._emit("feedback", dict(row))
        return dict(row)

    def counts(self):
        return self.rows("""SELECT
          (SELECT count(*) FROM events) events,
          (SELECT count(*) FROM decisions) decisions,
          (SELECT count(*) FROM outbound) outbound,
          (SELECT count(*) FROM outbound WHERE delivery_status='SENT') sent,
          (SELECT count(*) FROM decisions WHERE outcome LIKE 'ABORTED%') aborted,
          (SELECT count(*) FROM decisions WHERE outcome='SKIPPED') skipped,
          (SELECT count(*) FROM decisions WHERE outcome='SKIPPED'
            AND (reason_code GLOB 'CONTEXT_*' OR reason_code='CLICHE_SUPPRESSED_NO_REPLY')) no_reply,
          (SELECT count(*) FROM feedback) feedback""")[0]

    def query_page(self, table, *, limit, offset):
        if table not in AUDIT_TABLES:
            raise ValueError("未知审计表")
        with self.connect() as db:
            db.execute("BEGIN")
            total = db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            rows = db.execute(_PAGE_QUERIES[table] + " LIMIT ? OFFSET ?", (limit, min(offset, total)))
            return [dict(row) for row in rows], total

    def trace(self, trace_id: str) -> dict | None:
        # Keep one read snapshot across the event, its merged batch and the rating.
        with self.connect() as db:
            db.execute("BEGIN")

            def rows(query, *params):
                return [dict(row) for row in db.execute(query + " ORDER BY id", params)]

            batches = [
                row[0]
                for row in db.execute(
                    """
                SELECT batch_id FROM decisions WHERE trace_id=? AND batch_id <> ''
                UNION SELECT batch_id FROM outbound WHERE trace_id=? AND batch_id <> ''
                ORDER BY batch_id""",
                    (trace_id, trace_id),
                )
            ]
            related = " WHERE trace_id=? OR batch_id IN (SELECT value FROM json_each(?))"
            params = (trace_id, json.dumps(batches))
            decisions = rows("SELECT * FROM decisions" + related, *params)
            outbound = rows("SELECT * FROM outbound" + related, *params)
            traces = json.dumps(sorted({trace_id, *(r["trace_id"] for r in decisions + outbound)}))
            by_trace = " WHERE trace_id IN (SELECT value FROM json_each(?))"
            events = rows("SELECT * FROM events" + by_trace, traces)
            feedback = rows(
                "SELECT * FROM feedback"
                + by_trace
                + " OR outbound_id IN (SELECT value FROM json_each(?))",
                traces,
                json.dumps([r["id"] for r in outbound]),
            )

        if not (events or decisions or outbound or feedback):
            return None
        event = next((r for r in events if r["trace_id"] == trace_id), None)
        source = event or (events[0] if events else {})
        delivery = outbound[-1] if outbound else {}
        rule = delivery.get("rule_meta_json") or (decisions[-1]["meta_json"] if decisions else None)
        applied = json.loads(rule) if rule else {}
        quality = dict.fromkeys(("conversation_context", "graph_retrieval", "context_decision"))
        for row in [*reversed(decisions), *reversed(outbound)]:
            meta = json.loads(row.get("meta_json") or row.get("rule_meta_json") or "{}")
            if isinstance(meta.get("location_calendar"), dict):
                quality.setdefault("location_calendar", meta["location_calendar"])
            for key in quality:
                if quality[key] is None and isinstance(meta.get(key), dict):
                    quality[key] = meta[key]
            if all(value is not None for value in quality.values()):
                break
        ratable = next((r["id"] for r in reversed(outbound) if r["delivery_status"] == "SENT"), None)
        return {
            "trace_id": trace_id,
            "batch_ids": batches,
            "event": event,
            "events": events,
            "decisions": decisions,
            "outbound": outbound,
            "feedback": feedback,
            "summary": {
                **quality,
                **{key: source.get(key) for key in ("connector_id", "conv_type", "event_kind")},
                "agent_id": delivery.get("agent_id")
                or delivery.get("agent_profile")
                or applied.get("agent_id")
                or applied.get("bound_agent_id"),
                "model_used": delivery.get("model_used"),
                "applied_rule": applied,
                "latest_status": (decisions and decisions[-1]["outcome"])
                or (outbound and outbound[-1]["delivery_status"])
                or source.get("event_kind"),
                "ratable_outbound_id": ratable,
                "can_rate": ratable is not None,
                "current_rating": next(
                    (f["rating"] for f in feedback if f["outbound_id"] == ratable), None
                ),
            },
        }

    def recent(self, limit=100):
        return {
            key: self.rows(f"SELECT * FROM {key} ORDER BY id DESC LIMIT ?", (limit,))
            for key in ("events", "decisions", "outbound", "feedback")
        }


from .hosting import (
    ConnectorAlreadyBoundError,
    HostingError,
    HostingStore,
)

__all__ = [
    "Audit",
    "ConnectorAlreadyBoundError",
    "Database",
    "HostingError",
    "HostingStore",
    "now_ms",
]
