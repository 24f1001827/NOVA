"""SQLite persistent task state store enabling crash & backend-restart recovery."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from nova.memory.db import NovaDatabase


class TaskPersistenceStore:
    """Persists active/interrupted NOVA tasks in SQLite so they survive backend restarts."""

    def __init__(self, db: NovaDatabase) -> None:
        self.db = db

    def start_task(
        self,
        *,
        task_id: str,
        session_id: str,
        thread_id: str,
        user_objective: str,
        plan_summary: str = "",
    ) -> dict[str, Any]:
        ts = datetime.now(UTC).isoformat(timespec="seconds")
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO persistent_tasks (
                    task_id, session_id, thread_id, user_objective, status,
                    plan_summary, steps_completed_json, pending_approval_json,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, 'in_progress', ?, '[]', NULL, ?, ?)
                """,
                (task_id, session_id, thread_id, user_objective[:500], plan_summary[:500], ts, ts),
            )
        return self.get_task(task_id) or {}

    def update_task(
        self,
        task_id: str,
        *,
        status: str,
        steps_completed: list[str] | None = None,
        pending_approval: dict[str, Any] | None = None,
        plan_summary: str | None = None,
    ) -> None:
        ts = datetime.now(UTC).isoformat(timespec="seconds")
        existing = self.get_task(task_id)
        if existing is None:
            return
        steps_json = json.dumps(
            steps_completed if steps_completed is not None else existing["steps_completed"],
            ensure_ascii=False,
        )
        pending_json = (
            json.dumps(pending_approval, ensure_ascii=False, default=str)
            if pending_approval is not None
            else None
        )
        new_plan = plan_summary if plan_summary is not None else existing["plan_summary"]
        with self.db.connection() as conn:
            conn.execute(
                """
                UPDATE persistent_tasks
                SET status = ?, plan_summary = ?, steps_completed_json = ?,
                    pending_approval_json = ?, updated_at = ?
                WHERE task_id = ?
                """,
                (status, new_plan[:500], steps_json, pending_json, ts, task_id),
            )

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM persistent_tasks WHERE task_id = ?",
                (task_id,),
            ).fetchone()
        if row is None:
            return None
        item = dict(row)
        item["steps_completed"] = json.loads(item.pop("steps_completed_json", "[]"))
        raw_pending = item.pop("pending_approval_json", None)
        item["pending_approval"] = json.loads(raw_pending) if raw_pending else None
        return item

    def list_recoverable_tasks(self, limit: int = 10) -> list[dict[str, Any]]:
        """Return unfinished tasks ('in_progress' or 'awaiting_approval') that survived a restart."""
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM persistent_tasks
                WHERE status IN ('in_progress', 'awaiting_approval')
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["steps_completed"] = json.loads(item.pop("steps_completed_json", "[]"))
            raw_pending = item.pop("pending_approval_json", None)
            item["pending_approval"] = json.loads(raw_pending) if raw_pending else None
            out.append(item)
        return out
