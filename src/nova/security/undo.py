"""Deterministic undo journal for rolling back REVERSIBLE NOVA actions."""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pyperclip

from nova.core.types import UndoRecord
from nova.memory.db import NovaDatabase

UndoHandler = Callable[[dict[str, Any]], str]


def _undo_file_move(payload: dict[str, Any]) -> str:
    """Reverse one or more file/folder move or rename operations safely."""
    moves = payload.get("moves", [])
    if not moves:
        raise ValueError("No recorded file moves in undo payload.")

    restored = 0
    # Roll back in reverse order so chained moves unwind cleanly
    for item in reversed(moves):
        original_src = Path(item["from"])
        current_dst = Path(item["to"])
        if not current_dst.exists():
            raise FileNotFoundError(
                f"Cannot undo move: '{current_dst}' no longer exists at destination."
            )
        if original_src.exists():
            raise FileExistsError(
                f"Cannot undo move: '{original_src}' already exists and would be overwritten."
            )
        original_src.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(current_dst), str(original_src))
        restored += 1

    return f"Restored {restored} item(s) to their original path(s)."


def _undo_folder_create(payload: dict[str, Any]) -> str:
    """Remove a newly created directory only if it is still empty."""
    folder = Path(payload["path"])
    if not folder.exists():
        return f"Folder '{folder}' was already removed."
    if any(folder.iterdir()):
        raise OSError(
            f"Refusing to remove '{folder}' during undo because it is no longer empty."
        )
    folder.rmdir()
    return f"Removed empty created folder '{folder}'."


def _undo_clipboard_write(payload: dict[str, Any]) -> str:
    """Restore previous clipboard contents."""
    previous = payload.get("previous_text", "")
    pyperclip.copy(previous)
    return "Restored previous clipboard text."


def _undo_file_write(payload: dict[str, Any]) -> str:
    """Roll back a created or overwritten text file cleanly."""
    target = Path(payload["path"])
    existed = bool(payload.get("existed", False))
    if not existed:
        if target.exists():
            target.unlink()
            return f"Removed newly created file '{target}'."
        return f"File '{target}' was already removed."
    previous_content = payload.get("previous_content", "")
    target.write_text(str(previous_content), encoding="utf-8")
    return f"Restored previous contents of '{target}'."


class UndoManager:
    """Persists rollback receipts in SQLite and executes deterministic undo handlers."""

    def __init__(self, db: NovaDatabase) -> None:
        self.db = db
        self._handlers: dict[str, UndoHandler] = {
            "file_move": _undo_file_move,
            "folder_create": _undo_folder_create,
            "clipboard_write": _undo_clipboard_write,
            "file_write": _undo_file_write,
        }

    def register_handler(self, action_type: str, handler: UndoHandler) -> None:
        self._handlers[action_type] = handler

    def record(self, *, audit_id: int | None, tool_name: str, undo: UndoRecord) -> int:
        ts = datetime.now(UTC).isoformat(timespec="seconds")
        payload_json = json.dumps(undo.payload, ensure_ascii=False, default=str)
        with self.db.connection() as conn:
            cursor = conn.execute(
                """
                INSERT INTO undo_journal (
                    audit_id, timestamp, tool_name, action_type, summary, payload_json
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (audit_id, ts, tool_name, undo.action_type, undo.summary, payload_json),
            )
            return int(cursor.lastrowid or 0)

    def list_pending(self, limit: int = 10) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT id, timestamp, tool_name, action_type, summary
                FROM undo_journal
                WHERE undone_at IS NULL
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def undo_by_id(self, undo_id: int) -> dict[str, Any]:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM undo_journal WHERE id = ?",
                (undo_id,),
            ).fetchone()

        if row is None:
            raise ValueError(f"Undo entry #{undo_id} not found.")
        if row["undone_at"] is not None:
            raise ValueError(f"Undo entry #{undo_id} was already rolled back at {row['undone_at']}.")

        action_type = row["action_type"]
        handler = self._handlers.get(action_type)
        if handler is None:
            raise ValueError(f"No undo handler registered for action_type '{action_type}'.")

        payload = json.loads(row["payload_json"])
        message = handler(payload)

        undone_ts = datetime.now(UTC).isoformat(timespec="seconds")
        with self.db.connection() as conn:
            conn.execute(
                "UPDATE undo_journal SET undone_at = ? WHERE id = ?",
                (undone_ts, undo_id),
            )

        return {
            "undo_id": undo_id,
            "action_type": action_type,
            "original_summary": row["summary"],
            "rollback_result": message,
        }

    def undo_latest(self) -> dict[str, Any]:
        pending = self.list_pending(limit=1)
        if not pending:
            raise ValueError("No reversible actions are pending in the undo journal.")
        return self.undo_by_id(int(pending[0]["id"]))
