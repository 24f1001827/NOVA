"""Core data models for NOVA tools, safety tiers, and execution outcomes."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class RiskTier(StrEnum):
    """Execution permission tier assigned to every tool in NOVA."""

    READ_ONLY = "read_only"
    REVERSIBLE = "reversible"
    CONFIRM_REQUIRED = "confirm_required"


class UndoRecord(BaseModel):
    """Metadata needed to deterministically reverse a REVERSIBLE action."""

    action_type: str
    summary: str
    payload: dict[str, Any]


@dataclass
class ToolResultWithUndo:
    """Return wrapper used by reversible tools to attach rollback instructions."""

    data: Any
    undo: UndoRecord | None = None


class PendingApproval(BaseModel):
    """Represents a tool call paused at a human-in-the-loop permission checkpoint."""

    call_id: str
    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    risk_tier: RiskTier
    reason: str


class ToolExecutionOutcome(BaseModel):
    """Standardized envelope produced by the safety-wrapped tool executor."""

    ok: bool
    tool_name: str
    risk_tier: RiskTier
    data: Any = None
    error: str | None = None
    blocked: bool = False
    undo_id: int | None = None
    audit_id: int | None = None
    duration_ms: float = 0.0

    def to_model_payload(self) -> dict[str, Any]:
        """Serialize concise tool feedback for LLM consumption."""
        payload: dict[str, Any] = {"ok": self.ok}
        if self.ok:
            payload["data"] = self.data
            if self.undo_id is not None:
                payload["undo_id"] = self.undo_id
        else:
            payload["error"] = self.error or "Unknown tool execution error"
            if self.blocked:
                payload["blocked_by_policy"] = True
        return payload
