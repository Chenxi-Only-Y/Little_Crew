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
                        CREATE TABLE IF NOT EXISTS crew_threads (
                            id TEXT PRIMARY KEY, session TEXT NOT NULL, version TEXT NOT NULL,
                            updated REAL NOT NULL, data TEXT NOT NULL
                        );
                        CREATE INDEX IF NOT EXISTS crew_latest ON crew_threads(session,version,updated);
                        CREATE TABLE IF NOT EXISTS crew_boards (session TEXT PRIMARY KEY, board TEXT NOT NULL);
                        CREATE INDEX IF NOT EXISTS crew_board ON crew_boards(board);
                        CREATE TABLE IF NOT EXISTS crew_requests (
                            session TEXT, key TEXT, tid TEXT, signature TEXT, PRIMARY KEY(session,key)
                        );
                        CREATE TABLE IF NOT EXISTS crew_memory (
                            project TEXT, episode TEXT, thread TEXT PRIMARY KEY, note TEXT
                        );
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
                        CREATE TABLE IF NOT EXISTS production_chains (
                            id TEXT PRIMARY KEY, session TEXT NOT NULL, phase TEXT NOT NULL,
                            created REAL NOT NULL, payload TEXT NOT NULL
                        );
                        CREATE INDEX IF NOT EXISTS chain_session ON production_chains(session,created);
                        CREATE TABLE IF NOT EXISTS season_tickets (
                            ticket TEXT PRIMARY KEY, session TEXT NOT NULL, binding TEXT NOT NULL,
                            signature TEXT NOT NULL, expires REAL NOT NULL, result TEXT,
                            run_id TEXT UNIQUE, observed INTEGER NOT NULL DEFAULT 0
                        );
                        CREATE TABLE IF NOT EXISTS requests (
                            session TEXT NOT NULL, key TEXT NOT NULL, signature TEXT NOT NULL,
                            response TEXT, PRIMARY KEY(session, key)
                        );
                        CREATE TABLE IF NOT EXISTS director_feedback (
                            goal TEXT PRIMARY KEY, session TEXT NOT NULL, series TEXT NOT NULL,
                            scope TEXT NOT NULL, vote TEXT NOT NULL, text TEXT NOT NULL, updated REAL NOT NULL
                        );
                        CREATE INDEX IF NOT EXISTS feedback_session ON director_feedback(session,updated);
                        CREATE INDEX IF NOT EXISTS feedback_series ON director_feedback(series,scope,updated);
                        CREATE TABLE IF NOT EXISTS goals (
                            id TEXT PRIMARY KEY, session TEXT NOT NULL, version TEXT NOT NULL,
                            phase TEXT NOT NULL, action_id TEXT NOT NULL, run_id TEXT,
                            follow_up INTEGER NOT NULL DEFAULT 0, turns INTEGER NOT NULL DEFAULT 1,
                            detail TEXT NOT NULL DEFAULT '{}'
                        );
                        CREATE INDEX IF NOT EXISTS goal_run ON goals(run_id, phase);
                        CREATE INDEX IF NOT EXISTS goal_session ON goals(session, phase);
                        CREATE TABLE IF NOT EXISTS harness_links (
                            session TEXT PRIMARY KEY, fingerprint TEXT NOT NULL UNIQUE, expires REAL NOT NULL
                        );
                        CREATE TABLE IF NOT EXISTS harness_plugins (
                            client TEXT PRIMARY KEY, session TEXT NOT NULL, fingerprint TEXT NOT NULL UNIQUE,
                            expires REAL NOT NULL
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

