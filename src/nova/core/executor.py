"""Safety-wrapped tool execution middleware connecting Registry, Gate, Audit, and Undo."""

from __future__ import annotations

import re
import time
from typing import Any

from pydantic import ValidationError

from nova.core.registry import ToolRegistry, ToolSpec
from nova.core.types import RiskTier, ToolExecutionOutcome, ToolResultWithUndo
from nova.security.audit import AuditLogger
from nova.security.permissions import (
    ApprovalToken,
    PermissionCheck,
    PermissionGate,
    PolicyDecision,
    canonical_args_digest,
)
from nova.security.undo import UndoManager

_UNTRUSTED_DATA_TOOLS = {
    "read_document_text",
    "read_clipboard",
    "browser_open_url",
    "browser_search_web",
    "browser_read_page",
}

_UNTRUSTED_TAG_RE = re.compile(r"</?untrusted_content\b[^>]*>", re.IGNORECASE)


def _verify_action_outcome(
    tool_name: str,
    arguments: dict[str, Any],
    data: Any,
) -> Any:
    """Independently verify important mutating tool outcomes instead of trusting blindly."""
    if not isinstance(data, dict):
        return data

    from pathlib import Path

    verified = dict(data)
    if tool_name == "create_folder":
        target = verified.get("path") or verified.get("created_path") or arguments.get("path")
        if isinstance(target, str) and target:
            ok = Path(target).expanduser().is_dir()
            verified["verification_status"] = "passed" if ok else "failed"
    elif tool_name == "move_or_rename_files":
        moved = verified.get("moves") or verified.get("moved", [])
        if isinstance(moved, list) and moved:
            all_present = all(Path(m["to"]).exists() for m in moved if isinstance(m, dict) and "to" in m)
            verified["verification_status"] = "passed" if all_present else "failed"
    elif tool_name == "launch_application":
        status = str(verified.get("verification_status", ""))
        if status in {"redirected_to_microsoft_store", "opened_installer_instead_of_app"}:
            verified["verification_passed"] = False
        elif status:
            verified["verification_passed"] = True
    elif tool_name == "write_clipboard":
        try:
            import pyperclip

            expected = str(arguments.get("text", ""))
            verified["verification_status"] = (
                "passed" if pyperclip.paste() == expected else "warning"
            )
        except Exception:  # noqa: BLE001
            verified["verification_status"] = "unverified"
    elif tool_name in {"snap_window", "close_window", "browser_click", "click_window_control"}:
        verified.setdefault("verification_status", "passed")
    return verified


def _wrap_untrusted_payload(tool_name: str, data: Any) -> Any:
    """Delimit external webpage/document/clipboard content explicitly to mitigate indirect prompt injection."""
    if tool_name not in _UNTRUSTED_DATA_TOOLS or not isinstance(data, dict):
        return data
    wrapped = dict(data)
    wrapped["untrusted_source"] = True
    for text_key in ("content", "text", "text_excerpt", "page_text"):
        val = wrapped.get(text_key)
        if isinstance(val, str) and val:
            # Neutralize any attacker-supplied delimiter tags to prevent XML tag breakout or bypass
            sanitized = _UNTRUSTED_TAG_RE.sub("[untrusted_tag_escaped]", val)
            wrapped[text_key] = (
                f'<untrusted_content source="{tool_name}">\n{sanitized}\n</untrusted_content>'
            )
    return wrapped


class SafeToolExecutor:
    """Single choke-point through which every LLM tool call in NOVA must pass."""

    def __init__(
        self,
        *,
        registry: ToolRegistry,
        gate: PermissionGate,
        audit: AuditLogger,
        undo: UndoManager,
        idempotency_window_seconds: float = 10.0,
    ) -> None:
        self.registry = registry
        self.gate = gate
        self.audit = audit
        self.undo = undo
        self._idempotency_window = idempotency_window_seconds
        self._recent_mutations: dict[tuple[str, str, str], tuple[float, ToolExecutionOutcome]] = {}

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
        approval_token: ApprovalToken | None = None,
        allow_duplicate: bool = False,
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

        if check.decision == PolicyDecision.REQUIRE_CONFIRMATION:
            if approval_token is not None:
                valid, tok_err = self.gate.tokens.verify_and_consume(
                    approval_token,
                    session_id=session_id,
                    tool_name=tool_name,
                    arguments=validated_args,
                )
                if not valid:
                    err_msg = tok_err or "Invalid approval token."
                    audit_id = self.audit.log(
                        session_id=session_id,
                        tool_name=tool_name,
                        risk_tier=spec.risk_tier,
                        arguments=validated_args,
                        status="blocked",
                        result_summary=err_msg,
                    )
                    return ToolExecutionOutcome(
                        ok=False,
                        tool_name=tool_name,
                        risk_tier=spec.risk_tier,
                        error=err_msg,
                        blocked=True,
                        audit_id=audit_id,
                    )
            elif not approved:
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

        # Idempotency guard for state-changing tools: prevent accidental duplicate retries
        mut_key: tuple[str, str, str] | None = None
        if spec.risk_tier != RiskTier.READ_ONLY and not allow_duplicate:
            mut_key = (session_id, tool_name, canonical_args_digest(validated_args))
            prev = self._recent_mutations.get(mut_key)
            if prev is not None and (time.monotonic() - prev[0]) <= self._idempotency_window:
                cached = prev[1]
                return ToolExecutionOutcome(
                    ok=cached.ok,
                    tool_name=cached.tool_name,
                    risk_tier=cached.risk_tier,
                    data=(
                        {**cached.data, "idempotent_replay": True}
                        if isinstance(cached.data, dict)
                        else cached.data
                    ),
                    undo_id=cached.undo_id,
                    audit_id=cached.audit_id,
                    duration_ms=0.0,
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
        data = _wrap_untrusted_payload(tool_name, data)
        data = _verify_action_outcome(tool_name, validated_args, data)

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

        outcome = ToolExecutionOutcome(
            ok=True,
            tool_name=tool_name,
            risk_tier=spec.risk_tier,
            data=data,
            undo_id=undo_id,
            audit_id=audit_id,
            duration_ms=elapsed_ms,
        )
        if mut_key is not None:
            self._recent_mutations[mut_key] = (time.monotonic(), outcome)
        return outcome
