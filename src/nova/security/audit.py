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

    def log_request_trace(
        self,
        *,
        request_id: str,
        session_id: str,
        user_intent: str,
        provider_used: str,
        tools_called: list[str],
        plan_summary: str = "",
        permission_decisions: list[str] | None = None,
        permission_escalations: int = 0,
        verification_status: str = "not_applicable",
        recovery_attempted: bool = False,
        recovery_succeeded: bool = False,
        input_tokens: int = 0,
        output_tokens: int = 0,
        status: str = "completed",
        total_latency_ms: float = 0.0,
    ) -> int:
        """Persist a complete 9-field structured execution trace with token/cost observability."""
        ts = datetime.now(UTC).isoformat(timespec="seconds")
        # Conservative blended cloud estimate ($0.20 / 1M in, $0.60 / 1M out; $0 for local Ollama)
        est_cost = (
            0.0
            if "local" in provider_used.lower() or "ollama" in provider_used.lower()
            else round((input_tokens * 0.0000002) + (output_tokens * 0.0000006), 6)
        )
        with self.db.connection() as conn:
            cur = conn.execute(
                """
                INSERT INTO request_traces (
                    request_id, timestamp, session_id, user_intent, plan_summary,
                    provider_used, tools_called_json, permission_decisions_json,
                    permission_escalations, verification_status,
                    recovery_attempted, recovery_succeeded,
                    input_tokens, output_tokens, estimated_cost_usd,
                    status, total_latency_ms
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    request_id,
                    ts,
                    session_id,
                    user_intent[:400],
                    plan_summary[:400],
                    provider_used[:100],
                    json.dumps(tools_called, ensure_ascii=False),
                    json.dumps(permission_decisions or [], ensure_ascii=False),
                    permission_escalations,
                    verification_status,
                    1 if recovery_attempted else 0,
                    1 if recovery_succeeded else 0,
                    int(input_tokens),
                    int(output_tokens),
                    est_cost,
                    status,
                    round(total_latency_ms, 2),
                ),
            )
            return int(cur.lastrowid or 0)

    def list_recent_traces(self, limit: int = 25) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM request_traces ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        results: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["tools_called"] = json.loads(item.pop("tools_called_json", "[]"))
            item["permission_decisions"] = json.loads(
                item.pop("permission_decisions_json", "[]")
            )
            item["recovery_attempted"] = bool(item.get("recovery_attempted", 0))
            item["recovery_succeeded"] = bool(item.get("recovery_succeeded", 0))
            results.append(item)
        return results

    def get_diagnostics_summary(self) -> dict[str, Any]:
        """Compute live observability KPIs across audit_log and request_traces."""
        with self.db.connection() as conn:
            tool_row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_tools,
                    AVG(duration_ms) AS avg_tool_ms,
                    SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed_tools,
                    SUM(CASE WHEN status IN ('blocked', 'denied', 'awaiting_confirmation')
                        THEN 1 ELSE 0 END) AS gated_tools
                FROM audit_log
                """
            ).fetchone()
            trace_row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_requests,
                    AVG(total_latency_ms) AS avg_task_ms,
                    SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) AS completed_requests,
                    SUM(permission_escalations) AS total_escalations,
                    SUM(recovery_attempted) AS recovery_attempts,
                    SUM(recovery_succeeded) AS recovery_successes,
                    SUM(input_tokens) AS total_in_tokens,
                    SUM(output_tokens) AS total_out_tokens,
                    SUM(estimated_cost_usd) AS total_cost_usd
                FROM request_traces
                """
            ).fetchone()

        total_tools = int((tool_row["total_tools"] if tool_row else 0) or 0)
        failed_tools = int((tool_row["failed_tools"] if tool_row else 0) or 0)
        gated_tools = int((tool_row["gated_tools"] if tool_row else 0) or 0)
        total_reqs = int((trace_row["total_requests"] if trace_row else 0) or 0)
        completed_reqs = int((trace_row["completed_requests"] if trace_row else 0) or 0)
        rec_att = int((trace_row["recovery_attempts"] if trace_row else 0) or 0)
        rec_ok = int((trace_row["recovery_successes"] if trace_row else 0) or 0)

        return {
            "total_requests": total_reqs,
            "total_tool_calls": total_tools,
            "avg_tool_latency_ms": round(float((tool_row["avg_tool_ms"] if tool_row else 0.0) or 0.0), 2),
            "avg_task_latency_ms": round(float((trace_row["avg_task_ms"] if trace_row else 0.0) or 0.0), 2),
            "task_completion_rate": round((completed_reqs / total_reqs) * 100.0, 1) if total_reqs else 100.0,
            "failed_execution_rate": round((failed_tools / total_tools) * 100.0, 1) if total_tools else 0.0,
            "permission_escalation_rate": round((gated_tools / total_tools) * 100.0, 1) if total_tools else 0.0,
            "recovery_success_rate": round((rec_ok / rec_att) * 100.0, 1) if rec_att else 100.0,
            "total_input_tokens": int((trace_row["total_in_tokens"] if trace_row else 0) or 0),
            "total_output_tokens": int((trace_row["total_out_tokens"] if trace_row else 0) or 0),
            "estimated_cost_usd": round(float((trace_row["total_cost_usd"] if trace_row else 0.0) or 0.0), 5),
        }
