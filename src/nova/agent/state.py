"""Conversation turn models and LangGraph state schema for NOVA."""

from __future__ import annotations

from typing import Any, Literal, TypedDict

from pydantic import BaseModel, Field


class ToolCallRequest(BaseModel):
    """Normalized function call requested by an LLM provider."""

    id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class ToolCallResultItem(BaseModel):
    """Normalized result of a single tool invocation fed back to the LLM."""

    call_id: str
    name: str
    payload: dict[str, Any]


class ConversationTurn(BaseModel):
    """Provider-neutral conversation turn preserving native Gemini step signatures."""

    role: Literal["user", "assistant", "tool"]
    text: str = ""
    thought_summary: str = ""
    tool_calls: list[ToolCallRequest] = Field(default_factory=list)
    tool_results: list[ToolCallResultItem] = Field(default_factory=list)
    # Preserves raw Gemini Interactions API steps (including cryptographic thought signatures)
    gemini_raw_steps: list[dict[str, Any]] = Field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    failover_used: bool = False


class AgentEvent(BaseModel):
    """Structured telemetry event emitted during an objective's execution."""

    kind: Literal[
        "thought",
        "tool_call",
        "tool_result",
        "policy_blocked",
        "approval_denied",
    ]
    tool_name: str | None = None
    summary: str = ""
    undo_id: int | None = None
    ok: bool = True


class AgentGraphState(TypedDict):
    """Typed state flowing through NOVA's LangGraph workflow."""

    session_id: str
    voice_mode: bool
    history: list[dict[str, Any]]
    step_count: int
    max_steps: int
    pending_calls: list[dict[str, Any]]
    gated_calls: list[dict[str, Any]]
    final_text: str
    events: list[dict[str, Any]]
