"""Safety-wrapped tool execution middleware connecting Registry, Gate, Audit, and Undo."""

from __future__ import annotations

import time
from typing import Any

from pydantic import ValidationError

from nova.core.registry import ToolRegistry, ToolSpec
from nova.core.types import RiskTier, ToolExecutionOutcome, ToolResultWithUndo
from nova.security.audit import AuditLogger
from nova.security.permissions import PermissionCheck, PermissionGate, PolicyDecision
from nova.security.undo import UndoManager


class SafeToolExecutor:
    """Single choke-point through which every LLM tool call in NOVA must pass."""

    def __init__(
        self,
        *,
        registry: ToolRegistry,
        gate: PermissionGate,
        audit: AuditLogger,
        undo: UndoManager,
    ) -> None:
        self.registry = registry
        self.gate = gate
        self.audit = audit
        self.undo = undo

    def prepare_and_check(
        self, tool_name: str, raw_args: dict[str, Any] | None
    ) -> tuple[ToolSpec | None, dict[str, Any], PermissionCheck]:
        """Lookup tool, validate arguments via Pydantic, and evaluate safety policy."""
        spec = self.registry.get(tool_name)
        if spec is None:
            return (
                None,
                raw_args or {},
                PermissionCheck(
                    decision=PolicyDecision.BLOCK,
                    reason=f"Unknown tool '{tool_name}'.",
                ),
            )

        validated = spec.validate_arguments(raw_args)
        check = self.gate.evaluate(spec, validated)
        return spec, validated, check

    def record_denial(
        self,
        *,
        session_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        reason: str = "User declined confirmation.",
    ) -> ToolExecutionOutcome:
        """Log and return a clean outcome when the user rejects a CONFIRM_REQUIRED action."""
        spec = self.registry.get(tool_name)
        tier = spec.risk_tier if spec else RiskTier.CONFIRM_REQUIRED
        audit_id = self.audit.log(
            session_id=session_id,
            tool_name=tool_name,
            risk_tier=tier,
            arguments=arguments,
            status="denied",
            result_summary=reason,
        )
        return ToolExecutionOutcome(
            ok=False,
            tool_name=tool_name,
            risk_tier=tier,
            error=reason,
            audit_id=audit_id,
        )

    def execute(
        self,
        tool_name: str,
        raw_args: dict[str, Any] | None,
        *,
        session_id: str,
        approved: bool = False,
    ) -> ToolExecutionOutcome:
        """Validate, enforce policy, invoke tool, and record audit + undo receipts."""
        spec = self.registry.get(tool_name)
        if spec is None:
            audit_id = self.audit.log(
                session_id=session_id,
                tool_name=tool_name,
                risk_tier=RiskTier.READ_ONLY,
                arguments=raw_args or {},
                status="blocked",
                result_summary=f"Unknown tool '{tool_name}'.",
            )
            return ToolExecutionOutcome(
                ok=False,
                tool_name=tool_name,
                risk_tier=RiskTier.READ_ONLY,
                error=f"Tool '{tool_name}' is not registered.",
                blocked=True,
                audit_id=audit_id,
            )

        try:
            validated_args = spec.validate_arguments(raw_args)
        except ValidationError as exc:
            err_msg = f"Invalid arguments for '{tool_name}': {exc}"
            audit_id = self.audit.log(
                session_id=session_id,
                tool_name=tool_name,
                risk_tier=spec.risk_tier,
                arguments=raw_args or {},
                status="failed",
                result_summary=err_msg,
            )
            return ToolExecutionOutcome(
                ok=False,
                tool_name=tool_name,
                risk_tier=spec.risk_tier,
                error=err_msg,
                audit_id=audit_id,
            )

        check = self.gate.evaluate(spec, validated_args)

        # Hard blocks can NEVER be bypassed, even with approved=True
        if check.decision == PolicyDecision.BLOCK:
            audit_id = self.audit.log(
                session_id=session_id,
                tool_name=tool_name,
                risk_tier=spec.risk_tier,
                arguments=validated_args,
                status="blocked",
                result_summary=check.reason,
            )
            return ToolExecutionOutcome(
                ok=False,
                tool_name=tool_name,
                risk_tier=spec.risk_tier,
                error=check.reason,
                blocked=True,
                audit_id=audit_id,
            )

        if check.decision == PolicyDecision.REQUIRE_CONFIRMATION and not approved:
            err_msg = f"Explicit user confirmation required: {check.reason}"
            audit_id = self.audit.log(
                session_id=session_id,
                tool_name=tool_name,
                risk_tier=spec.risk_tier,
                arguments=validated_args,
                status="awaiting_confirmation",
                result_summary=err_msg,
            )
            return ToolExecutionOutcome(
                ok=False,
                tool_name=tool_name,
                risk_tier=spec.risk_tier,
                error=err_msg,
                audit_id=audit_id,
            )

        start = time.perf_counter()
        try:
            raw_result = spec.fn(**validated_args)
        except Exception as exc:  # noqa: BLE001
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            err_msg = f"{type(exc).__name__}: {exc}"
            audit_id = self.audit.log(
                session_id=session_id,
                tool_name=tool_name,
                risk_tier=spec.risk_tier,
                arguments=validated_args,
                status="failed",
                result_summary=err_msg,
                duration_ms=elapsed_ms,
            )
            return ToolExecutionOutcome(
                ok=False,
                tool_name=tool_name,
                risk_tier=spec.risk_tier,
                error=err_msg,
                audit_id=audit_id,
                duration_ms=elapsed_ms,
            )

        elapsed_ms = (time.perf_counter() - start) * 1000.0
        undo_record = None
        data = raw_result
        if isinstance(raw_result, ToolResultWithUndo):
            data = raw_result.data
            undo_record = raw_result.undo

        audit_id = self.audit.log(
            session_id=session_id,
            tool_name=tool_name,
            risk_tier=spec.risk_tier,
            arguments=validated_args,
            status="executed",
            result_summary=str(data),
            duration_ms=elapsed_ms,
        )

        undo_id: int | None = None
        if undo_record is not None:
            undo_id = self.undo.record(
                audit_id=audit_id,
                tool_name=tool_name,
                undo=undo_record,
            )

        return ToolExecutionOutcome(
            ok=True,
            tool_name=tool_name,
            risk_tier=spec.risk_tier,
            data=data,
            undo_id=undo_id,
            audit_id=audit_id,
            duration_ms=elapsed_ms,
        )
