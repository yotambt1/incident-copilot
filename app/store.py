"""SQLite storage for incidents, their timeline and engineer feedback.

SQLite keeps the service a single container with no extra infra; the file
lives on a volume (PVC in Kubernetes) so incidents survive restarts.
"""

import json
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS incidents (
    id          TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL,
    alertname   TEXT NOT NULL,
    labels      TEXT NOT NULL,
    status      TEXT NOT NULL,
    opened_at   REAL NOT NULL,
    resolved_at REAL,
    repeats     INTEGER NOT NULL DEFAULT 0,
    brief       TEXT,
    runbooks    TEXT,
    evidence    TEXT,
    k8s         TEXT,
    similar     TEXT,
    postmortem  TEXT,
    helpful     INTEGER
);
CREATE INDEX IF NOT EXISTS idx_fp ON incidents(fingerprint, status);
CREATE TABLE IF NOT EXISTS events (
    incident_id TEXT NOT NULL,
    at          REAL NOT NULL,
    kind        TEXT NOT NULL,
    detail      TEXT
);
"""

JSON_FIELDS = ("labels", "brief", "runbooks", "evidence", "k8s", "similar")


class Store:
    def __init__(self, path: str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        with self.lock:
            self.db.executescript(SCHEMA)

    def _row(self, row) -> dict | None:
        if row is None:
            return None
        d = dict(row)
        for f in JSON_FIELDS:
            d[f] = json.loads(d[f]) if d[f] else None
        d["helpful"] = None if d["helpful"] is None else bool(d["helpful"])
        return d

    def event(self, incident_id: str, kind: str, detail: str = "") -> None:
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO events VALUES (?, ?, ?, ?)", (incident_id, time.time(), kind, detail)
            )

    def open_firing(self, fingerprint: str) -> dict | None:
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM incidents WHERE fingerprint = ? AND status = 'firing'", (fingerprint,)
            ).fetchone()
        return self._row(row)

    def create(self, inc: dict) -> None:
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO incidents (id, fingerprint, alertname, labels, status, opened_at) "
                "VALUES (?, ?, ?, ?, 'firing', ?)",
                (inc["id"], inc["fingerprint"], inc["alertname"], json.dumps(inc["labels"]), inc["opened_at"]),
            )
        self.event(inc["id"], "opened", inc["alertname"])

    def update(self, incident_id: str, **fields) -> None:
        if not fields:
            return
        cols, vals = [], []
        for k, v in fields.items():
            cols.append(f"{k} = ?")
            vals.append(json.dumps(v) if k in JSON_FIELDS else v)
        with self.lock, self.db:
            self.db.execute(f"UPDATE incidents SET {', '.join(cols)} WHERE id = ?", (*vals, incident_id))

    def bump_repeat(self, incident_id: str) -> None:
        with self.lock, self.db:
            self.db.execute("UPDATE incidents SET repeats = repeats + 1 WHERE id = ?", (incident_id,))
        self.event(incident_id, "repeat")

    def resolve(self, fingerprint: str) -> str | None:
        inc = self.open_firing(fingerprint)
        if not inc:
            return None
        self.update(inc["id"], status="resolved", resolved_at=time.time())
        self.event(inc["id"], "resolved")
        return inc["id"]

    def get(self, incident_id: str) -> dict | None:
        with self.lock:
            row = self.db.execute("SELECT * FROM incidents WHERE id = ?", (incident_id,)).fetchone()
        inc = self._row(row)
        if inc:
            inc["timeline"] = self.timeline(incident_id)
        return inc

    def timeline(self, incident_id: str) -> list[dict]:
        with self.lock:
            rows = self.db.execute(
                "SELECT at, kind, detail FROM events WHERE incident_id = ? ORDER BY at", (incident_id,)
            ).fetchall()
        return [dict(r) for r in rows]

    def recent(self, limit: int = 100) -> list[dict]:
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM incidents ORDER BY opened_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._row(r) for r in rows]

    def past_analyzed(self, exclude_id: str, limit: int = 200) -> list[dict]:
        """Earlier incidents that have a brief, newest first: the corpus for 'seen this before?'."""
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM incidents WHERE id != ? AND brief IS NOT NULL ORDER BY opened_at DESC LIMIT ?",
                (exclude_id, limit),
            ).fetchall()
        return [self._row(r) for r in rows]

    def clear(self) -> None:
        with self.lock, self.db:
            self.db.execute("DELETE FROM incidents")
            self.db.execute("DELETE FROM events")
