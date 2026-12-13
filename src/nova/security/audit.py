"""Immutable SQLite audit logging for all NOVA tool evaluations and executions."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from nova.core.types import RiskTier
from nova.memory.db import NovaDatabase


class AuditLogger:
    """Records every tool execution, denial, failure, and policy block."""

    def __init__(self, db: NovaDatabase) -> None:
        self.db = db

    def log(
        self,
        *,
        session_id: str,
        tool_name: str,
        risk_tier: RiskTier,
        arguments: dict[str, Any],
        status: str,
        result_summary: str,
        duration_ms: float = 0.0,
    ) -> int:
        ts = datetime.now(UTC).isoformat(timespec="seconds")
        args_json = json.dumps(arguments, ensure_ascii=False, default=str)
        summary = result_summary[:500]

        with self.db.connection() as conn:
            cursor = conn.execute(
                """
                INSERT INTO audit_log (
                    timestamp, session_id, tool_name, risk_tier,
                    arguments_json, status, result_summary, duration_ms
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ts,
                    session_id,
                    tool_name,
                    risk_tier.value,
                    args_json,
                    status,
                    summary,
                    round(duration_ms, 2),
                ),
            )
            return int(cursor.lastrowid or 0)

    def list_recent(self, limit: int = 20, session_id: str | None = None) -> list[dict[str, Any]]:
        query = "SELECT * FROM audit_log"
        params: list[Any] = []
        if session_id:
            query += " WHERE session_id = ?"
            params.append(session_id)
        query += " ORDER BY id DESC LIMIT ?"
        params.append(limit)

        with self.db.connection() as conn:
            rows = conn.execute(query, params).fetchall()
        return [dict(row) for row in rows]
