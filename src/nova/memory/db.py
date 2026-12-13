"""SQLite persistence backbone (WAL + FTS5) for audit logs, undo receipts, and 4-layer memory."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    session_id TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    risk_tier TEXT NOT NULL,
    arguments_json TEXT NOT NULL,
    status TEXT NOT NULL,
    result_summary TEXT NOT NULL,
    duration_ms REAL NOT NULL DEFAULT 0.0
);

CREATE TABLE IF NOT EXISTS undo_journal (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    audit_id INTEGER,
    timestamp TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    action_type TEXT NOT NULL,
    summary TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    undone_at TEXT,
    FOREIGN KEY (audit_id) REFERENCES audit_log(id)
);

CREATE TABLE IF NOT EXISTS preferences (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS projects (
    name TEXT PRIMARY KEY,
    working_directory TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'in_progress',
    last_known_task TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS episodes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    session_id TEXT NOT NULL,
    user_objective TEXT NOT NULL,
    tools_used_json TEXT NOT NULL DEFAULT '[]',
    outcome_summary TEXT NOT NULL,
    embedding_json TEXT
);

CREATE TABLE IF NOT EXISTS semantic_facts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'general',
    topic TEXT NOT NULL,
    fact TEXT NOT NULL,
    embedding_json TEXT
);

CREATE VIRTUAL TABLE IF NOT EXISTS episodes_fts USING fts5(
    user_objective,
    outcome_summary,
    tools_used_json,
    content='episodes',
    content_rowid='id'
);

CREATE VIRTUAL TABLE IF NOT EXISTS semantic_facts_fts USING fts5(
    category,
    topic,
    fact,
    content='semantic_facts',
    content_rowid='id'
);

CREATE TRIGGER IF NOT EXISTS episodes_ai AFTER INSERT ON episodes BEGIN
    INSERT INTO episodes_fts(rowid, user_objective, outcome_summary, tools_used_json)
    VALUES (new.id, new.user_objective, new.outcome_summary, new.tools_used_json);
END;

CREATE TRIGGER IF NOT EXISTS episodes_ad AFTER DELETE ON episodes BEGIN
    INSERT INTO episodes_fts(episodes_fts, rowid, user_objective, outcome_summary, tools_used_json)
    VALUES ('delete', old.id, old.user_objective, old.outcome_summary, old.tools_used_json);
END;

CREATE TRIGGER IF NOT EXISTS semantic_facts_ai AFTER INSERT ON semantic_facts BEGIN
    INSERT INTO semantic_facts_fts(rowid, category, topic, fact)
    VALUES (new.id, new.category, new.topic, new.fact);
END;

CREATE TRIGGER IF NOT EXISTS semantic_facts_ad AFTER DELETE ON semantic_facts BEGIN
    INSERT INTO semantic_facts_fts(semantic_facts_fts, rowid, category, topic, fact)
    VALUES ('delete', old.id, old.category, old.topic, old.fact);
END;

CREATE INDEX IF NOT EXISTS idx_audit_session ON audit_log(session_id);
CREATE INDEX IF NOT EXISTS idx_undo_active ON undo_journal(undone_at);
CREATE INDEX IF NOT EXISTS idx_episodes_ts ON episodes(timestamp);
CREATE INDEX IF NOT EXISTS idx_facts_topic ON semantic_facts(topic);
"""


class NovaDatabase:
    """Lightweight SQLite manager configured with WAL mode, FTS5 indexes, and row dicts."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self) -> None:
        with self.connection() as conn:
            conn.executescript(_SCHEMA_SQL)

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
