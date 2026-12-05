"""SQLite journal for director sessions, consent and event replay."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from threading import Lock
from time import time

from little_crew.runtime.director_policy import redact


def encode(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class DirectorJournal:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._init_lock = Lock()
        self._initialized = False

    @contextmanager
    def connect(self, *, write: bool = False):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            with self._init_lock:
                if not self._initialized:
                    db.executescript("""
                        CREATE TABLE IF NOT EXISTS sessions (
                            id TEXT PRIMARY KEY, project TEXT NOT NULL, episode TEXT NOT NULL,
                            mode TEXT NOT NULL, version TEXT NOT NULL, context TEXT NOT NULL
                        );
                        CREATE TABLE IF NOT EXISTS events (
                            seq INTEGER PRIMARY KEY, session TEXT NOT NULL, kind TEXT NOT NULL,
                            at REAL NOT NULL, payload TEXT NOT NULL
                        );
                        CREATE INDEX IF NOT EXISTS session_events ON events(session, seq);
                        CREATE INDEX IF NOT EXISTS session_event_kind ON events(session, kind, seq);
                        CREATE TABLE IF NOT EXISTS actions (
                            id TEXT PRIMARY KEY, session TEXT NOT NULL, version TEXT NOT NULL,
                            context TEXT NOT NULL, card TEXT NOT NULL, proposal TEXT NOT NULL,
                            status TEXT NOT NULL, run_id TEXT, decision_key TEXT, response TEXT
                        );
                        CREATE INDEX IF NOT EXISTS session_actions ON actions(session, status);
                        CREATE TABLE IF NOT EXISTS task_observations (
                            action_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL
                        );
                        CREATE TABLE IF NOT EXISTS requests (
                            session TEXT NOT NULL, key TEXT NOT NULL, signature TEXT NOT NULL,
                            response TEXT, PRIMARY KEY(session, key)
                        );
                    """)
                    self._initialized = True
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db

    @staticmethod
    def append(db, session: str, event: dict) -> int:
        return db.execute("INSERT INTO events(session, kind, at, payload) VALUES (?, ?, ?, ?)",
                          (session, event["kind"], time(), encode(redact(event)))).lastrowid

    def emit(self, session: str, event: dict) -> int:
        with self.connect(write=True) as db:
            return self.append(db, session, event)

    def events(self, session: str, after: int, *, audit: bool = False, limit: int = 120) -> list[dict]:
        with self.connect() as db:
            rows = db.execute(
                """SELECT seq, at, payload FROM events WHERE session = ? AND seq > ?
                   AND (? OR kind <> 'context') ORDER BY seq LIMIT ?""", (session, after, audit, limit))
            return [{**redact(json.loads(row["payload"])), "seq": row["seq"], "timestamp": row["at"], "sessionId": session}
                    for row in rows]

