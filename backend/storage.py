import json
import logging
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger("fleet")
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS nodes (
 id TEXT PRIMARY KEY, source TEXT NOT NULL, name TEXT NOT NULL, location TEXT NOT NULL,
 settings TEXT NOT NULL, mode TEXT NOT NULL DEFAULT 'AUTO', manual_pwm INTEGER,
 last_seen REAL, heartbeat REAL, health TEXT NOT NULL DEFAULT 'AWAITING', override TEXT);
CREATE TABLE IF NOT EXISTS telemetry (
 id INTEGER PRIMARY KEY, node TEXT NOT NULL REFERENCES nodes(id), t REAL NOT NULL, received REAL NOT NULL,
 boot TEXT NOT NULL, seq INTEGER NOT NULL, raw TEXT NOT NULL, frame TEXT NOT NULL,
 UNIQUE(node,boot,seq));
CREATE INDEX IF NOT EXISTS telemetry_time ON telemetry(node,t DESC);
CREATE TABLE IF NOT EXISTS incidents (
 id TEXT PRIMARY KEY, node TEXT NOT NULL REFERENCES nodes(id), kind TEXT NOT NULL,
 opened REAL NOT NULL, last_seen REAL NOT NULL, severity TEXT NOT NULL, status TEXT NOT NULL,
 outcome TEXT NOT NULL, diagnosis TEXT NOT NULL, baseline TEXT NOT NULL,
 verification TEXT NOT NULL, ack REAL, note TEXT, closed REAL);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_cause ON incidents(node,kind) WHERE closed IS NULL;
CREATE INDEX IF NOT EXISTS incident_time ON incidents(opened DESC);
CREATE TABLE IF NOT EXISTS commands (
 id TEXT PRIMARY KEY, node TEXT NOT NULL REFERENCES nodes(id), incident TEXT REFERENCES incidents(id),
 issued REAL NOT NULL, expires REAL NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL,
 attempts INTEGER NOT NULL DEFAULT 0, last_try REAL, ack TEXT);
CREATE INDEX IF NOT EXISTS command_time ON commands(node,issued DESC);
CREATE TABLE IF NOT EXISTS command_feedback (
 command TEXT PRIMARY KEY REFERENCES commands(id), node TEXT NOT NULL, status TEXT NOT NULL, data TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS feedback_pending ON command_feedback(node,status);
CREATE TABLE IF NOT EXISTS events (
 id INTEGER PRIMARY KEY, t REAL NOT NULL, node TEXT REFERENCES nodes(id), incident TEXT REFERENCES incidents(id),
 command TEXT REFERENCES commands(id), type TEXT NOT NULL, detail TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS events_time ON events(t DESC);
CREATE INDEX IF NOT EXISTS events_incident ON events(incident,id);
"""

def pack(obj):
    return json.dumps(obj, separators=(",", ":"), allow_nan=False)

def utc(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat().replace("+00:00", "Z")

class Store:
    def __init__(self, path, config):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        columns={r["name"] for r in self.db.execute("PRAGMA table_info(nodes)").fetchall()}
        if "manual_load" not in columns:           # databases created before the load actuator existed
            self.db.execute("ALTER TABLE nodes ADD COLUMN manual_load INTEGER")
        with self.tx():
            for n in config.nodes:
                self.execute("""INSERT INTO nodes(id,source,name,location,settings) VALUES(?,?,?,?,?)
                    ON CONFLICT(id) DO UPDATE SET name=excluded.name, location=excluded.location
                    WHERE nodes.source=excluded.source""",
                    (n.id,n.source,n.name,n.location,pack(config.policy.model_dump())))
                if self.one("SELECT source FROM nodes WHERE id=?", (n.id,))["source"] != n.source:
                    raise ValueError(f"Source changed for existing node {n.id}")
            self.execute("INSERT OR IGNORE INTO meta VALUES('fleet',?)",(pack(config.fleet.model_dump()),))

    @contextmanager
    def tx(self):
        with self.lock:
            outer = not self.db.in_transaction
            if outer:
                self.db.execute("BEGIN IMMEDIATE")
            try:
                yield
                if outer:
                    self.db.commit()
            except BaseException:
                if outer:
                    self.db.rollback()
                raise

    def execute(self, sql, args=()):
        with self.lock:
            return self.db.execute(sql, args)

    def all(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def one(self, sql, args=()):
        with self.lock:
            r = self.db.execute(sql, args).fetchone()
            return dict(r) if r else None

    def event(self, t, kind, detail, node=None, incident=None, command=None):
        self.execute("INSERT INTO events(t,node,incident,command,type,detail) VALUES(?,?,?,?,?,?)",
                     (t,node,incident,command,kind,pack(detail)))
        log.info(pack(dict(timestamp=utc(t),event=kind,node_id=node,incident_id=incident,command_id=command)))

    def close(self):
        with self.lock:
            self.db.close()
