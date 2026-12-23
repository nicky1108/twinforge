"""Transactional hosting state. No message bodies or resolved credentials belong here."""

import json
import sqlite3
import threading
from collections.abc import Callable
from contextlib import contextmanager

from twinforge.config import AgentSettings
from twinforge.privacy import redact

from . import Database, now_ms


class HostingError(Exception):
    def __init__(self, status_code, code, message, **context):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.payload = {"code": code, "message": message, "detail": message, **context}


class ConnectorAlreadyBoundError(HostingError):
    def __init__(self, twin, target, conflicts):
        first = conflicts[0]
        super().__init__(
            409,
            "CONNECTOR_ALREADY_BOUND",
            f"连接器 {first['connector_id']} 当前由 {first['current_agent_name']} 独占管理，请确认换绑",
            twin_id=twin,
            requested_agent_id=target,
            conflicts=conflicts,
            **first,
        )


_META = """
CREATE TABLE IF NOT EXISTS hosting_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

"""


_MODEL_COLUMNS = {"reply_model": "", "graph_model": "", "model_catalog_json": "{}"}


def _config_schema(version, table="agent_configs"):
    protocols = "'acp', 'cli', 'mock'"
    ma_columns = ""
    constraints = "CHECK (protocol IS NULL OR protocol != 'cli' OR cli_mode IS NOT NULL)"
    if version >= 2:
        protocols += ", 'ma_openapi'"
        ma_columns = """    ma_base_url          TEXT NOT NULL DEFAULT '',
    ma_workspace_id      TEXT NOT NULL DEFAULT '',
    ma_remote_agent_id   TEXT NOT NULL DEFAULT '',
    ma_token_env_var     TEXT NOT NULL DEFAULT '',
    ma_meta_json         TEXT NOT NULL DEFAULT '{}',
"""
        constraints = """CHECK (
        protocol IS NULL
        OR (protocol = 'cli' AND cli_mode IS NOT NULL)
        OR (protocol != 'cli' AND cli_mode IS NULL)
    ),
    CHECK (
        protocol IS NULL OR protocol != 'ma_openapi' OR (
            ma_base_url != '' AND ma_workspace_id != ''
            AND ma_remote_agent_id != '' AND ma_token_env_var != ''
        )
    )"""
    if version >= 4:
        protocols += ", 'app_server'"
    model_columns = ""
    if version >= 3:
        model_columns = "".join(
            f"    {column} TEXT NOT NULL DEFAULT '{default}',\n"
            for column, default in _MODEL_COLUMNS.items()
        )
    return f"""
CREATE TABLE IF NOT EXISTS {table} (
    twin_id              TEXT NOT NULL DEFAULT 'default',
    agent_id             TEXT NOT NULL,
    status               TEXT NOT NULL
                         CHECK (status IN (
                             'uninstalled',
                             'detected',
                             'linked_stopped',
                             'running',
                             'error'
                         )),
    protocol             TEXT
                         CHECK (protocol IS NULL OR protocol IN ({protocols})),
    cli_mode             TEXT
                         CHECK (cli_mode IS NULL OR cli_mode IN ('stream_json_daemon', 'oneshot_exec')),
    binary_path          TEXT NOT NULL DEFAULT '',
    command_args_json    TEXT NOT NULL DEFAULT '[]',
    model                TEXT NOT NULL DEFAULT '',
{model_columns}    reasoning_effort     TEXT NOT NULL DEFAULT '',
    workdir              TEXT NOT NULL DEFAULT '',
    env_passthrough_json TEXT NOT NULL DEFAULT '[]',
{ma_columns}    max_turns            INTEGER NOT NULL DEFAULT 25
                         CHECK (max_turns >= 1 AND max_turns <= 500),
    timeout_sec          REAL NOT NULL DEFAULT 45.0
                         CHECK (timeout_sec > 0 AND timeout_sec <= 600),
    hosted_mode          TEXT
                         CHECK (hosted_mode IS NULL OR hosted_mode IN ('subprocess', 'logical', 'in_process')),
    pid                  INTEGER,
    started_at_ms        INTEGER,
    linked_at            INTEGER,
    last_probe_at        INTEGER,
    last_error           TEXT NOT NULL DEFAULT '',
    acp_meta_json        TEXT NOT NULL DEFAULT '{{}}',
    updated_at_ms        INTEGER NOT NULL,
    PRIMARY KEY (twin_id, agent_id),
    CHECK (
        status NOT IN ('linked_stopped', 'running')
        OR (linked_at IS NOT NULL AND protocol IS NOT NULL)
    ),
    {constraints}
);
"""


_AUXILIARY = """
CREATE UNIQUE INDEX IF NOT EXISTS uq_agent_configs_one_running_per_twin
    ON agent_configs(twin_id)
    WHERE status = 'running';

CREATE INDEX IF NOT EXISTS idx_agent_configs_twin_status
    ON agent_configs(twin_id, status);

CREATE TABLE IF NOT EXISTS agent_probe_snapshots (
    twin_id                  TEXT NOT NULL DEFAULT 'default',
    agent_id                 TEXT NOT NULL,
    binary                   TEXT NOT NULL,
    display_name             TEXT NOT NULL,
    installed                INTEGER NOT NULL DEFAULT 0 CHECK (installed IN (0, 1)),
    binary_path              TEXT,
    version                  TEXT NOT NULL DEFAULT '',
    supported_protocols_json TEXT NOT NULL DEFAULT '[]',
    supported_cli_modes_json TEXT NOT NULL DEFAULT '[]',
    recommended_protocol     TEXT,
    recommended_cli_mode     TEXT,
    acp_command_json         TEXT NOT NULL DEFAULT '[]',
    acp_info_json            TEXT NOT NULL DEFAULT '{}',
    supports_json            INTEGER NOT NULL DEFAULT 0 CHECK (supports_json IN (0, 1)),
    supports_sandbox         INTEGER NOT NULL DEFAULT 0 CHECK (supports_sandbox IN (0, 1)),
    reason                   TEXT NOT NULL DEFAULT '',
    probed_at_ms             INTEGER NOT NULL,
    PRIMARY KEY (twin_id, agent_id)
);

CREATE TABLE IF NOT EXISTS connector_agent_bindings (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    twin_id       TEXT NOT NULL DEFAULT 'default',
    connector_id  TEXT NOT NULL,
    agent_id      TEXT NOT NULL,
    bound_at_ms   INTEGER NOT NULL,
    updated_at_ms INTEGER NOT NULL,
    UNIQUE (twin_id, connector_id),
    FOREIGN KEY (twin_id, agent_id)
        REFERENCES agent_configs(twin_id, agent_id)
        ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_connector_bindings_twin_agent
    ON connector_agent_bindings(twin_id, agent_id);
"""


SCHEMA_V1 = _META + _config_schema(1) + _AUXILIARY
SCHEMA_V2 = _META + _config_schema(2) + _AUXILIARY
SCHEMA_V3 = _META + _config_schema(3) + _AUXILIARY


def _execute(db, schema):
    # executescript would commit the enclosing BEGIN IMMEDIATE before running the DDL.
    for statement in schema.split(";"):
        if statement.strip():
            db.execute(statement)


def _rebuild_configs(db, version):
    db.execute(_config_schema(version, "agent_configs_new"))
    columns = ",".join(row[1] for row in db.execute("PRAGMA table_info(agent_configs)"))
    db.execute(f"INSERT INTO agent_configs_new ({columns}) SELECT {columns} FROM agent_configs")
    db.execute("DROP TABLE agent_configs")
    db.execute("ALTER TABLE agent_configs_new RENAME TO agent_configs")
    _execute(db, _META + _AUXILIARY)


def _migrate_v3(db):
    existing = {row[1] for row in db.execute("PRAGMA table_info(agent_configs)")}
    for column, default in _MODEL_COLUMNS.items():
        if column not in existing:
            db.execute(
                f"ALTER TABLE agent_configs ADD COLUMN {column} TEXT NOT NULL DEFAULT '{default}'"
            )
    db.execute("UPDATE agent_configs SET reply_model=model WHERE reply_model='' AND model!=''")


def _migrate_v4(db):
    _rebuild_configs(db, 4)
    existing = {row[1] for row in db.execute("PRAGMA table_info(agent_probe_snapshots)")}
    for column, default in {
        "probe_source": "none",
        "auth_status": "unknown",
        "auth_detail": "",
        "checked_locations_json": "[]",
        "app_server_command_json": "[]",
    }.items():
        if column not in existing:
            db.execute(
                f"ALTER TABLE agent_probe_snapshots ADD COLUMN {column} TEXT NOT NULL DEFAULT '{default}'"
            )


_MULTI_AGENT = """
DROP INDEX IF EXISTS uq_agent_configs_one_running_per_twin;
CREATE TABLE IF NOT EXISTS connector_takeover_pauses (
    twin_id TEXT NOT NULL DEFAULT 'default',
    connector_id TEXT NOT NULL,
    conv_hash TEXT NOT NULL,
    trigger_mode TEXT NOT NULL CHECK(trigger_mode IN ('owner_reply', 'owner_read')),
    paused_at_ms INTEGER NOT NULL,
    pause_until_ms INTEGER NOT NULL,
    PRIMARY KEY (twin_id, connector_id, conv_hash)
);
CREATE INDEX IF NOT EXISTS idx_takeover_pauses_expiry
    ON connector_takeover_pauses(twin_id, connector_id, pause_until_ms);
"""


MIGRATIONS: dict[int, Callable[[sqlite3.Connection], None]] = {
    1: lambda db: _execute(db, SCHEMA_V1),
    2: lambda db: _rebuild_configs(db, 2),
    3: _migrate_v3,
    4: _migrate_v4,
    5: lambda db: _execute(db, _MULTI_AGENT),
}


def unpack(row):
    result = {}
    for key, value in dict(row).items():
        if key.endswith("_json") and key != "supports_json":
            result[key.removesuffix("_json")] = json.loads(value)
        else:
            result[key] = value
    return result


class HostingStore(Database):
    def __init__(self, folder, twin_id):
        self.twin_id = twin_id
        self._lock = threading.RLock()
        super().__init__(folder / "runtime.db", "")
        # SQLite ignores foreign_keys changes inside a transaction. Hold the
        # writer lock from the version read through the final integrity check.
        with self._lock, self.connect() as db:
            db.execute("PRAGMA foreign_keys=OFF")
            try:
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    version = db.execute("PRAGMA user_version").fetchone()[0]
                    if version > max(MIGRATIONS):
                        raise RuntimeError("托管数据库版本过高")
                    if version == 0:
                        _execute(db, SCHEMA_V3)
                        version = 3
                    for number in range(version + 1, max(MIGRATIONS) + 1):
                        MIGRATIONS[number](db)
                    if db.execute("PRAGMA foreign_key_check").fetchone():
                        raise RuntimeError("托管数据库外键检查失败")
                    db.execute(f"PRAGMA user_version={max(MIGRATIONS)}")
            finally:
                db.execute("PRAGMA foreign_keys=ON")

    @contextmanager
    def write(self):
        with self._lock, self.connect(write=True) as db:
            yield db

    def bootstrap_from_workspace(self, ws, env_defaults=None):
        with self.write() as db:
            if db.execute(
                "SELECT 1 FROM hosting_meta WHERE key='bootstrapped' AND value='1'"
            ).fetchone():
                return
            aid = ws.agents.primary
            if (
                aid == "qwenwork-ma"
                or db.execute(
                    "SELECT 1 FROM agent_configs WHERE twin_id=? AND linked_at IS NOT NULL",
                    (self.twin_id,),
                ).fetchone()
            ):
                # A routing preference cannot authenticate a remote Agent.
                db.execute("INSERT OR REPLACE INTO hosting_meta VALUES('bootstrapped','1')")
                return
            profile = ws.agents.profiles.get(aid, AgentSettings())
            mock = aid == "mock"
            daemon = aid == "agy" and profile.transport != "oneshot_exec"
            mode = "stream_json_daemon" if daemon else "oneshot_exec"
            now = now_ms()
            db.execute(
                """INSERT OR REPLACE INTO agent_configs
                (twin_id,agent_id,status,protocol,cli_mode,model,reply_model,reasoning_effort,max_turns,
                timeout_sec,hosted_mode,linked_at,updated_at_ms,env_passthrough_json)
                VALUES(?,?,'linked_stopped',?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    self.twin_id,
                    aid,
                    "mock" if mock else "cli",
                    None if mock else mode,
                    profile.model,
                    profile.model,
                    profile.effort,
                    profile.max_turns,
                    profile.timeout_sec,
                    "in_process" if mock else "subprocess" if daemon else "logical",
                    now,
                    now,
                    json.dumps(env_defaults or []),
                ),
            )
            for cid in ("simulator", "dingtalk", "feishu"):
                if cid == "simulator" or getattr(ws, cid).enabled:
                    db.execute(
                        """INSERT INTO connector_agent_bindings
                        (twin_id,connector_id,agent_id,bound_at_ms,updated_at_ms) VALUES(?,?,?,?,?)""",
                        (self.twin_id, cid, aid, now, now),
                    )
            if mock:
                db.execute("INSERT INTO hosting_meta VALUES('bootstrap_autostart_agent','mock')")
            db.execute("INSERT OR REPLACE INTO hosting_meta VALUES('bootstrapped','1')")

    def reconcile_on_startup(self):
        with self.write() as db:
            running = db.execute(
                """UPDATE agent_configs SET status='linked_stopped',pid=NULL,
                started_at_ms=NULL,updated_at_ms=?,last_error=CASE WHEN protocol='mock' THEN ''
                ELSE '服务重启后已回收上次托管会话，请重新启动' END
                WHERE twin_id=? AND status='running' RETURNING agent_id""",
                (now_ms(), self.twin_id),
            ).fetchall()
            return any(row[0] == "mock" for row in running) or bool(
                db.execute(
                    "SELECT 1 FROM hosting_meta WHERE key='bootstrap_autostart_agent' AND value='mock'"
                ).fetchone()
            )

    def save_snapshots(self, items):
        with self.write() as db:
            for item in items:
                db.execute(
                    """INSERT OR REPLACE INTO agent_probe_snapshots
                    (twin_id,agent_id,binary,display_name,installed,binary_path,version,
                    supported_protocols_json,supported_cli_modes_json,recommended_protocol,
                    recommended_cli_mode,acp_command_json,acp_info_json,supports_json,supports_sandbox,
                    reason,probed_at_ms,probe_source,auth_status,auth_detail,checked_locations_json,
                    app_server_command_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        self.twin_id,
                        item.id,
                        item.binary,
                        item.display_name,
                        item.installed,
                        item.path,
                        item.version,
                        json.dumps(item.supported_protocols),
                        json.dumps(item.supported_cli_modes),
                        item.recommended_protocol,
                        item.recommended_cli_mode,
                        json.dumps(item.acp_command),
                        json.dumps(item.acp_info),
                        item.supports_json,
                        item.supports_sandbox,
                        item.reason,
                        item.probed_at_ms,
                        item.probe_source,
                        item.auth_status,
                        item.auth_detail,
                        json.dumps(item.checked_locations),
                        json.dumps(item.app_server_command),
                    ),
                )
                db.execute(
                    """INSERT INTO agent_configs(twin_id,agent_id,status,last_probe_at,updated_at_ms)
                    VALUES(?,?,?,?,?) ON CONFLICT(twin_id,agent_id) DO UPDATE SET
                    last_probe_at=excluded.last_probe_at,updated_at_ms=excluded.updated_at_ms,
                    status=CASE WHEN linked_at IS NULL THEN excluded.status ELSE status END""",
                    (self.twin_id, item.id, item.status, item.probed_at_ms, now_ms()),
                )

    def snapshots(self):
        return [
            unpack(row)
            for row in self.rows("SELECT * FROM agent_probe_snapshots WHERE twin_id=?", (self.twin_id,))
        ]

    def configs(self):
        return {
            row["agent_id"]: unpack(row)
            for row in self.rows("SELECT * FROM agent_configs WHERE twin_id=?", (self.twin_id,))
        }

    def running_agents(self):
        return [
            unpack(row)
            for row in self.rows(
                """SELECT * FROM agent_configs WHERE twin_id=? AND status='running'
               ORDER BY started_at_ms, agent_id""",
                (self.twin_id,),
            )
        ]

    def running(self):
        return next(iter(self.running_agents()), None)

    @contextmanager
    def _pauses(self, cid):
        with self.write() as db:
            now = now_ms()
            db.execute(
                """DELETE FROM connector_takeover_pauses
                WHERE twin_id=? AND connector_id=? AND pause_until_ms<=?""",
                (self.twin_id, cid, now),
            )
            yield db, now

    def pause_summary(self, cid):
        with self._pauses(cid) as (db, _):
            return db.execute(
                """SELECT count(*), min(pause_until_ms)
                FROM connector_takeover_pauses WHERE twin_id=? AND connector_id=?""",
                (self.twin_id, cid),
            ).fetchone()

    def set_takeover_pause(self, cid, conv_hash, trigger_mode, seconds):
        with self._pauses(cid) as (db, now):
            end = now + seconds * 1000
            db.execute(
                """INSERT OR REPLACE INTO connector_takeover_pauses
                (twin_id,connector_id,conv_hash,trigger_mode,paused_at_ms,pause_until_ms)
                VALUES (?,?,?,?,?,?)""",
                (self.twin_id, cid, conv_hash, trigger_mode, now, end),
            )
            return {
                "conv_hash": conv_hash,
                "trigger_mode": trigger_mode,
                "paused_at_ms": now,
                "pause_until_ms": end,
                "remaining_sec": seconds,
            }

    def list_takeover_pauses(self, cid, conv_hash=None):
        with self._pauses(cid) as (db, now):
            return [
                dict(row)
                for row in db.execute(
                    """
                SELECT conv_hash,trigger_mode,paused_at_ms,pause_until_ms,
                       (pause_until_ms - ? + 999) / 1000 AS remaining_sec
                FROM connector_takeover_pauses WHERE twin_id=? AND connector_id=?
                  AND (? IS NULL OR conv_hash=?) ORDER BY pause_until_ms""",
                    (now, self.twin_id, cid, conv_hash, conv_hash),
                )
            ]

    def get_takeover_pause(self, cid, conv_hash):
        return next(iter(self.list_takeover_pauses(cid, conv_hash)), None)

    def clear_takeover_pauses(self, cid, conv_hash=None):
        with self._pauses(cid) as (db, _):
            return db.execute(
                """DELETE FROM connector_takeover_pauses
                WHERE twin_id=? AND connector_id=? AND (? IS NULL OR conv_hash=?)""",
                (self.twin_id, cid, conv_hash, conv_hash),
            ).rowcount

    def clamp_takeover_pauses(self, cid, seconds):
        with self._pauses(cid) as (db, now):
            end = now + seconds * 1000
            return db.execute(
                """UPDATE connector_takeover_pauses SET pause_until_ms=?
                WHERE twin_id=? AND connector_id=? AND pause_until_ms>?""",
                (end, self.twin_id, cid, end),
            ).rowcount

    def save_link(self, aid, link, hosted_mode, acp_meta, ma_meta=None):
        ma = link.protocol == "ma_openapi"
        now = now_ms()
        with self.write() as db:
            db.execute(
                """UPDATE agent_configs SET status='linked_stopped',protocol=?,cli_mode=?,
                binary_path=?,command_args_json=?,model=?,reply_model=?,graph_model=?,model_catalog_json='{}',
                reasoning_effort=?,workdir=?,env_passthrough_json=?,
                max_turns=?,timeout_sec=?,hosted_mode=?,pid=NULL,started_at_ms=NULL,linked_at=?,
                last_probe_at=?,last_error='',acp_meta_json=?,
                ma_base_url=?,ma_workspace_id=?,ma_remote_agent_id=?,ma_token_env_var=?,ma_meta_json=?,updated_at_ms=? WHERE twin_id=? AND agent_id=?""",
                (
                    link.protocol,
                    link.cli_mode,
                    link.binary_path,
                    json.dumps(link.command_args),
                    link.reply_model,
                    link.reply_model,
                    link.graph_model,
                    link.reasoning_effort,
                    link.workdir,
                    json.dumps(link.env_passthrough),
                    link.max_turns,
                    link.timeout_sec,
                    hosted_mode,
                    now,
                    now,
                    json.dumps(acp_meta),
                    link.base_url if ma else "",
                    link.workspace_id if ma else "",
                    link.remote_agent_id if ma else "",
                    link.token_env_var if ma else "",
                    json.dumps(ma_meta or {}),
                    now,
                    self.twin_id,
                    aid,
                ),
            )

    def update_models(self, aid, reply_model, graph_model):
        with self.write() as db:
            db.execute(
                """UPDATE agent_configs SET model=?,reply_model=?,graph_model=?,updated_at_ms=?
                WHERE twin_id=? AND agent_id=? AND linked_at IS NOT NULL""",
                (reply_model, reply_model, graph_model, now_ms(), self.twin_id, aid),
            )

    def save_model_catalog(self, aid, catalog):
        with self.write() as db:
            db.execute(
                """UPDATE agent_configs SET model_catalog_json=?,updated_at_ms=?
                WHERE twin_id=? AND agent_id=? AND linked_at IS NOT NULL""",
                (catalog.model_dump_json() if catalog else "{}", now_ms(), self.twin_id, aid),
            )

    def record_action(self, aid, action):
        with self.write() as db:
            db.execute(
                """UPDATE agent_configs SET
                ma_meta_json=json_set(ma_meta_json,'$.last_action_required',json(?)),updated_at_ms=?
                WHERE twin_id=? AND agent_id=? AND protocol='ma_openapi'""",
                (json.dumps(action), now_ms(), self.twin_id, aid),
            )

    def record_error(self, aid, message):
        with self.write() as db:
            db.execute(
                "UPDATE agent_configs SET last_error=?,updated_at_ms=? WHERE twin_id=? AND agent_id=?",
                (redact(message)[:400], now_ms(), self.twin_id, aid),
            )

    def sync_profiles(self, profiles):
        with self.write() as db:
            for aid, profile in profiles.items():
                db.execute(
                    """UPDATE agent_configs SET model=?,reply_model=?,reasoning_effort=?,max_turns=?,
                    timeout_sec=?,updated_at_ms=? WHERE twin_id=? AND agent_id=? AND linked_at IS NOT NULL""",
                    (
                        profile.model,
                        profile.model,
                        profile.effort,
                        profile.max_turns,
                        profile.timeout_sec,
                        now_ms(),
                        self.twin_id,
                        aid,
                    ),
                )

    def unlink(self, aid, status, force):
        with self.write() as db:
            params = self.twin_id, aid
            bound = [
                r[0]
                for r in db.execute(
                    """SELECT connector_id FROM connector_agent_bindings
                WHERE twin_id=? AND agent_id=? ORDER BY connector_id""",
                    params,
                )
            ]
            if bound and not force:
                raise HostingError(
                    409,
                    "AGENT_HAS_BOUND_CONNECTORS",
                    "该 Agent 仍在管理连接器",
                    twin_id=self.twin_id,
                    agent_id=aid,
                    bound_connector_ids=bound,
                )
            db.execute("DELETE FROM connector_agent_bindings WHERE twin_id=? AND agent_id=?", params)
            db.execute("DELETE FROM agent_configs WHERE twin_id=? AND agent_id=?", params)
            db.execute(
                "INSERT INTO agent_configs(twin_id,agent_id,status,updated_at_ms) VALUES(?,?,?,?)",
                (*params, status, now_ms()),
            )
            return bound

    def set_state(self, aid, status, *, pid=None, started_at_ms=None, error=""):
        with self.write() as db:
            db.execute(
                """UPDATE agent_configs SET status=?,pid=?,started_at_ms=?,last_error=?,
                updated_at_ms=? WHERE twin_id=? AND agent_id=?""",
                (status, pid, started_at_ms, redact(error)[:400], now_ms(), self.twin_id, aid),
            )
            if status == "running":
                db.execute("DELETE FROM hosting_meta WHERE key='bootstrap_autostart_agent'")

    def bindings(self):
        return {
            r["connector_id"]: r
            for r in self.rows(
                """SELECT b.connector_id,b.agent_id,b.bound_at_ms,
            a.status AS agent_status,a.protocol AS agent_protocol,s.display_name AS agent_name
            FROM connector_agent_bindings b JOIN agent_configs a USING(twin_id,agent_id)
            LEFT JOIN agent_probe_snapshots s USING(twin_id,agent_id) WHERE b.twin_id=? ORDER BY b.connector_id""",
                (self.twin_id,),
            )
        }

    def bind(self, ids, aid, reassign=False, *, remove=False):
        """Check the whole batch and return previous owners from the same transaction."""
        with self.write() as db:
            if not remove:
                row = db.execute(
                    "SELECT status,linked_at FROM agent_configs WHERE twin_id=? AND agent_id=?",
                    (self.twin_id, aid),
                ).fetchone()
                if not row or row["linked_at"] is None:
                    raise HostingError(
                        409,
                        "AGENT_NOT_LINKED",
                        "请先链接 Agent",
                        twin_id=self.twin_id,
                        agent_id=aid,
                        status=row["status"] if row else "uninstalled",
                    )
            previous = {}
            conflicts = []
            for cid in ids:
                row = db.execute(
                    """SELECT b.agent_id,s.display_name FROM connector_agent_bindings b
                    LEFT JOIN agent_probe_snapshots s USING(twin_id,agent_id)
                    WHERE b.twin_id=? AND b.connector_id=?""",
                    (self.twin_id, cid),
                ).fetchone()
                previous[cid] = row[0] if row else None
                if row and aid and row[0] != aid and not reassign:
                    conflicts.append(
                        {
                            "connector_id": cid,
                            "current_agent_id": row[0],
                            "current_agent_name": row[1] or row[0],
                        }
                    )
            if conflicts:
                raise ConnectorAlreadyBoundError(self.twin_id, aid, conflicts)
            now = now_ms()
            for cid, owner in previous.items():
                if remove:
                    db.execute(
                        "DELETE FROM connector_agent_bindings WHERE twin_id=? AND connector_id=?",
                        (self.twin_id, cid),
                    )
                elif owner != aid:
                    db.execute(
                        """INSERT INTO connector_agent_bindings
                        (twin_id,connector_id,agent_id,bound_at_ms,updated_at_ms) VALUES(?,?,?,?,?)
                        ON CONFLICT(twin_id,connector_id) DO UPDATE SET
                        agent_id=excluded.agent_id, bound_at_ms=excluded.bound_at_ms, updated_at_ms=excluded.updated_at_ms""",
                        (self.twin_id, cid, aid, now, now),
                    )
            return previous
