"""Print history and favourites (SQLite)."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at  REAL    NOT NULL,
    template    TEXT    NOT NULL,
    title       TEXT    NOT NULL,
    data        TEXT    NOT NULL,
    printer     TEXT    NOT NULL,
    media       TEXT    NOT NULL,
    orientation TEXT    NOT NULL DEFAULT 'auto',
    length_mm   REAL,
    copies      INTEGER NOT NULL DEFAULT 1,
    ok          INTEGER NOT NULL,
    message     TEXT    NOT NULL DEFAULT '',
    favorite    INTEGER NOT NULL DEFAULT 0,
    kind        TEXT    NOT NULL DEFAULT 'single',  -- 'single' | 'batch' (data = {"rows": [...]})
    state       TEXT    NOT NULL DEFAULT 'printed'  -- printed | failed | queued | printing | cancelled
);
CREATE INDEX IF NOT EXISTS jobs_created ON jobs(created_at DESC);
"""


class History:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._db.executescript(SCHEMA)
            cols = {r[1] for r in self._db.execute("PRAGMA table_info(jobs)")}
            if "kind" not in cols:  # databases created by v0.1
                self._db.execute("ALTER TABLE jobs ADD COLUMN kind TEXT NOT NULL DEFAULT 'single'")
                self._db.commit()
            if "state" not in cols:  # databases created before the print queue
                self._db.execute("ALTER TABLE jobs ADD COLUMN state TEXT NOT NULL DEFAULT 'printed'")
                self._db.execute("UPDATE jobs SET state = CASE WHEN ok THEN 'printed' ELSE 'failed' END")
                self._db.commit()
            self._db.execute("CREATE INDEX IF NOT EXISTS jobs_state ON jobs(state)")
            self._db.commit()

    def add(self, **job: Any) -> int:
        job = dict(job)
        job["data"] = json.dumps(job["data"])
        job.setdefault("created_at", time.time())
        cols = ", ".join(job)
        marks = ", ".join("?" for _ in job)
        with self._lock, self._db:
            cur = self._db.execute(f"INSERT INTO jobs ({cols}) VALUES ({marks})", list(job.values()))
            return int(cur.lastrowid)

    def get(self, job_id: int) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return self._row(row) if row else None

    def list(self, limit: int = 50, favorites: bool = False, query: str = "") -> list[dict]:
        sql = "SELECT * FROM jobs WHERE 1=1"
        args: list[Any] = []
        if favorites:
            sql += " AND favorite = 1"
        if query:
            sql += " AND (title LIKE ? OR data LIKE ?)"
            args += [f"%{query}%", f"%{query}%"]
        sql += " ORDER BY created_at DESC LIMIT ?"
        args.append(limit)
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [self._row(r) for r in rows]

    def queued(self, printer: str | None = None) -> list[dict]:
        """Jobs waiting for their printer, oldest first."""
        sql = "SELECT * FROM jobs WHERE state = 'queued'"
        args: list[Any] = []
        if printer:
            sql += " AND printer = ?"
            args.append(printer)
        with self._lock:
            rows = self._db.execute(sql + " ORDER BY created_at ASC, id ASC", args).fetchall()
        return [self._row(r) for r in rows]

    def update(self, job_id: int, only_if_state: str | None = None, **fields: Any) -> bool:
        """Change a job; with ``only_if_state`` only if it is still in that state (no races)."""
        if not fields:
            return False
        sets = ", ".join(f"{k} = ?" for k in fields)
        sql = f"UPDATE jobs SET {sets} WHERE id = ?"
        args = list(fields.values()) + [job_id]
        if only_if_state:
            sql += " AND state = ?"
            args.append(only_if_state)
        with self._lock, self._db:
            return self._db.execute(sql, args).rowcount > 0

    def set_favorite(self, job_id: int, favorite: bool) -> bool:
        with self._lock, self._db:
            cur = self._db.execute("UPDATE jobs SET favorite = ? WHERE id = ?", (int(favorite), job_id))
            return cur.rowcount > 0

    def delete(self, job_id: int) -> bool:
        with self._lock, self._db:
            cur = self._db.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
            return cur.rowcount > 0

    @staticmethod
    def _row(row: sqlite3.Row) -> dict:
        d = dict(row)
        d["data"] = json.loads(d["data"])
        d["ok"] = bool(d["ok"])
        d["favorite"] = bool(d["favorite"])
        return d
