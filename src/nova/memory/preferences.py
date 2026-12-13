"""Structured memory store for user preferences, folder aliases, and active projects."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from nova.memory.db import NovaDatabase


class StructuredMemoryStore:
    """Maintains inspectable, reliable records for preferences and ongoing projects."""

    def __init__(self, db: NovaDatabase) -> None:
        self.db = db

    def set_preference(self, key: str, value: Any) -> dict[str, Any]:
        ts = datetime.now(UTC).isoformat(timespec="seconds")
        normalized_key = key.strip().lower()
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO preferences (key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = excluded.updated_at
                """,
                (normalized_key, json.dumps(value, ensure_ascii=False), ts),
            )
        return {"key": normalized_key, "value": value, "updated_at": ts}

    def get_preference(self, key: str) -> Any | None:
        normalized_key = key.strip().lower()
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT value_json FROM preferences WHERE key = ?",
                (normalized_key,),
            ).fetchone()
        return json.loads(row["value_json"]) if row else None

    def list_preferences(self) -> dict[str, Any]:
        with self.db.connection() as conn:
            rows = conn.execute("SELECT key, value_json FROM preferences ORDER BY key").fetchall()
        return {row["key"]: json.loads(row["value_json"]) for row in rows}

    def upsert_project(
        self,
        *,
        name: str,
        working_directory: str,
        status: str = "in_progress",
        last_known_task: str = "",
        notes: str = "",
    ) -> dict[str, Any]:
        ts = datetime.now(UTC).isoformat(timespec="seconds")
        clean_name = name.strip()
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO projects (
                    name, working_directory, status, last_known_task, notes, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    working_directory = excluded.working_directory,
                    status = excluded.status,
                    last_known_task = excluded.last_known_task,
                    notes = excluded.notes,
                    updated_at = excluded.updated_at
                """,
                (clean_name, working_directory, status, last_known_task, notes, ts),
            )
        return {
            "name": clean_name,
            "working_directory": working_directory,
            "status": status,
            "last_known_task": last_known_task,
            "notes": notes,
            "updated_at": ts,
        }

    def list_projects(self) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM projects ORDER BY updated_at DESC"
            ).fetchall()
        return [dict(row) for row in rows]

    def delete_preference(self, key: str) -> bool:
        normalized_key = key.strip().lower()
        with self.db.connection() as conn:
            cur = conn.execute("DELETE FROM preferences WHERE key = ?", (normalized_key,))
            return cur.rowcount > 0

    def delete_project(self, name: str) -> bool:
        clean_name = name.strip()
        with self.db.connection() as conn:
            cur = conn.execute("DELETE FROM projects WHERE lower(name) = lower(?)", (clean_name,))
            return cur.rowcount > 0
