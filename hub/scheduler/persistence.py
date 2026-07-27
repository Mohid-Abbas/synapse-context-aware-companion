"""SQLite-backed store for scheduled tasks and telemetry.

The schema is intentionally small. Tasks are append-only; firing flips a
flag rather than deleting the row, so we keep an audit trail for the demo.
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Optional


SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    description TEXT    NOT NULL,
    fire_at     INTEGER NOT NULL,        -- epoch seconds
    priority    INTEGER NOT NULL DEFAULT 1,
    speaker     TEXT,
    source      TEXT,                    -- transcript | manual | nav
    fired       INTEGER NOT NULL DEFAULT 0,
    created_at  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tasks_fire_at
    ON tasks(fire_at) WHERE fired = 0;

CREATE TABLE IF NOT EXISTS telemetry (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      INTEGER NOT NULL,
    topic   TEXT    NOT NULL,
    payload TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_telemetry_ts ON telemetry(ts);
"""


class Store:
    def __init__(self, db_path: str):
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        # isolation_level=None -> autocommit; check_same_thread False because
        # the scheduler may write from a different thread later if we move
        # heavy AI off the event loop.
        self._db = sqlite3.connect(db_path,
                                   isolation_level=None,
                                   check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)

    # ---- tasks ------------------------------------------------------------

    def add_task(self, description: str, fire_at: int,
                 priority: int = 1, speaker: Optional[str] = None,
                 source: str = "transcript") -> int:
        cur = self._db.execute(
            "INSERT INTO tasks(description, fire_at, priority, speaker, "
            "                  source, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (description, fire_at, priority, speaker, source,
             int(time.time())))
        return cur.lastrowid

    def pending_tasks(self) -> list[dict]:
        cur = self._db.execute(
            "SELECT id, description, fire_at, priority, speaker, source "
            "FROM tasks WHERE fired = 0 ORDER BY fire_at")
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]

    def mark_fired(self, task_id: int) -> None:
        self._db.execute("UPDATE tasks SET fired = 1 WHERE id = ?",
                         (task_id,))

    # ---- telemetry --------------------------------------------------------

    def log_telemetry(self, topic: str, payload: dict | str) -> None:
        body = payload if isinstance(payload, str) else json.dumps(payload)
        self._db.execute(
            "INSERT INTO telemetry(ts, topic, payload) VALUES (?, ?, ?)",
            (int(time.time()), topic, body))
