"""Optional child ledger in audit.db. The parent still reserves the batch once."""

import json
from dataclasses import asdict
from datetime import datetime
from zoneinfo import ZoneInfo

from twinforge.config import digest
from twinforge.storage import now_ms

SCHEMA = """
CREATE TABLE IF NOT EXISTS outbound_actions(
 batch_id TEXT NOT NULL REFERENCES outbound(batch_id), position INTEGER NOT NULL,
 idempotency_key TEXT UNIQUE NOT NULL, kind TEXT NOT NULL, plugin_id TEXT NOT NULL,
 account_hash TEXT NOT NULL, conv_hash TEXT NOT NULL, resource_hash TEXT,
 status TEXT NOT NULL, remote_hash TEXT, created_at_ms INTEGER NOT NULL,
 PRIMARY KEY(batch_id,position)
);
CREATE INDEX IF NOT EXISTS action_usage ON outbound_actions(account_hash,plugin_id,created_at_ms);
CREATE INDEX IF NOT EXISTS action_receipt ON outbound_actions(account_hash,remote_hash);
CREATE TABLE IF NOT EXISTS plugin_audit(
 id INTEGER PRIMARY KEY, batch_id TEXT NOT NULL, connector_id TEXT NOT NULL,
 mode TEXT NOT NULL, record TEXT NOT NULL, created_at_ms INTEGER NOT NULL
);
"""


class ActionStore:
    def __init__(self, audit):
        self.audit = audit
        with audit.connect() as db:
            db.executescript(SCHEMA)

    def log(self, ctx, record, *, mode=None):
        mode = mode or getattr(ctx.ws.reply_plugins, record.plugin_id).mode
        with self.audit.connect(write=True) as db:
            db.execute(
                "INSERT INTO plugin_audit VALUES(NULL,?,?,?,?,?)",
                (ctx.batch_id, ctx.event.connector_id, mode, json.dumps(asdict(record)), now_ms()),
            )

    def recent(self, limit=100):
        rows = self.audit.rows("SELECT * FROM plugin_audit ORDER BY id DESC LIMIT ?", (limit,))
        for row in rows:
            row.update(json.loads(row.pop("record")))
        return rows

    def usage(self, ctx, plugin_id, *, exclude_batch=""):
        options = getattr(ctx.ws.reply_plugins, plugin_id).options
        now = now_ms()
        midnight = datetime.fromtimestamp(now / 1000, ZoneInfo("Asia/Shanghai")).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        day_start = int(midnight.timestamp() * 1000)
        gif = plugin_id == "gif_reply"
        cooldown = options.cooldown_hours * 3600 if gif else options.cooldown_seconds
        cutoff = now - cooldown * 1000
        dedup = now - options.dedup_days * 86_400_000 if gif else now
        rows = self.audit.rows(
            """SELECT conv_hash,resource_hash,created_at_ms FROM outbound_actions
               WHERE account_hash=? AND plugin_id=? AND created_at_ms>=? AND batch_id<>?
               AND kind<>'text' AND status IN ('PENDING','SENT','DELIVERY_UNKNOWN')""",
            (ctx.account, plugin_id, min(day_start, cutoff, dedup), exclude_batch),
        )
        conv = self.audit.hash(ctx.event.conversation_id)
        if sum(r["created_at_ms"] >= day_start for r in rows) >= options.daily_cap:
            return "DAILY_CAP", set()
        if any(r["conv_hash"] == conv and r["created_at_ms"] > cutoff for r in rows):
            return "COOLDOWN", set()
        return "", {r["resource_hash"] for r in rows if gif and r["created_at_ms"] > dedup}

    def limited(self, ctx, plugin_id, resource="", *, exclude_batch=""):
        limit, recent = self.usage(ctx, plugin_id, exclude_batch=exclude_batch)
        if resource and self.audit.hash(resource) in recent:
            return "DEDUP"
        return limit

    def reserve(self, ctx, plugin_id, kinds, resource):
        keys = [digest("action", ctx.batch_id, str(i), kind) for i, kind in enumerate(kinds, 1)]
        with self.audit.connect(write=True) as db:
            for pos, (key, kind) in enumerate(zip(keys, kinds), 1):
                db.execute(
                    """INSERT INTO outbound_actions VALUES(?,?,?,?,?,?,?,?, 'PENDING',NULL,?)""",
                    (
                        ctx.batch_id,
                        pos,
                        key,
                        kind,
                        plugin_id,
                        ctx.account,
                        self.audit.hash(ctx.event.conversation_id),
                        self.audit.hash(resource) if kind != "text" else None,
                        now_ms(),
                    ),
                )
        return keys

    def begin(self, key):
        # A crash after this point is an unknown delivery. Never replay it.
        with self.audit.connect(write=True) as db:
            return bool(
                db.execute(
                    """UPDATE outbound_actions SET status='DELIVERY_UNKNOWN'
                        WHERE idempotency_key=? AND status='PENDING'""",
                    (key,),
                ).rowcount
            )

    def finish(self, key, status, remote_id=None):
        with self.audit.connect(write=True) as db:
            db.execute(
                """UPDATE outbound_actions SET status=?,remote_hash=?
                       WHERE idempotency_key=? AND status='DELIVERY_UNKNOWN'""",
                (status, self.audit.hash(remote_id) if remote_id else None, key),
            )

    def cancel_pending(self, batch_id):
        with self.audit.connect(write=True) as db:
            db.execute(
                """UPDATE outbound_actions SET status='CANCELLED'
                        WHERE batch_id=? AND status='PENDING'""",
                (batch_id,),
            )

    def history_exclusions(self, account, conv_hash, since):
        # One snapshot per import. Missing remote IDs exclude nearby messages
        # conservatively. The child ledger outlives the short echo window.
        rows = self.audit.rows(
            """SELECT remote_hash,created_at_ms FROM outbound_actions
               WHERE account_hash=? AND conv_hash=? AND created_at_ms>=?
               AND status IN ('SENT','DELIVERY_UNKNOWN')
               UNION ALL SELECT remote_msg_hash,sent_at_ms FROM outbound_fingerprints
               WHERE connector_id='dingtalk' AND conv_hash=? AND sent_at_ms>=?""",
            (account, conv_hash, since - 60_000, conv_hash, since - 60_000),
        )
        return (
            {r["remote_hash"] for r in rows if r["remote_hash"]},
            [r["created_at_ms"] for r in rows if not r["remote_hash"]],
        )
