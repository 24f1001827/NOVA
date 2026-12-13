"""LangGraph state machine implementing NOVA's Observe -> Reason -> Gate -> Act loop."""

from __future__ import annotations

from typing import Any

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from pydantic import ValidationError

from nova.agent.prompts import build_system_prompt
from nova.agent.providers import LLMProvider
from nova.agent.state import (
    AgentEvent,
    AgentGraphState,
    ConversationTurn,
    ToolCallRequest,
    ToolCallResultItem,
)
from nova.core.executor import SafeToolExecutor
from nova.memory.preferences import StructuredMemoryStore
from nova.memory.semantic import HybridMemoryEngine
from nova.security.permissions import PolicyDecision


def build_agent_graph(
    *,
    provider: LLMProvider,
    executor: SafeToolExecutor,
    memory: StructuredMemoryStore,
    hybrid_memory: HybridMemoryEngine | None = None,
    checkpointer: MemorySaver | None = None,
) -> Any:
    """Compile NOVA's stateful ReAct + Permission Checkpoint LangGraph."""

    def reason_node(state: AgentGraphState) -> dict[str, Any]:
        turns = [ConversationTurn.model_validate(item) for item in state["history"]]
        events = list(state.get("events", []))

        if state["step_count"] >= state["max_steps"]:
            stop_msg = (
                "Reached maximum tool-execution step limit for this turn. "
                "Summarizing progress so far."
            )
            return {
                "pending_calls": [],
                "final_text": stop_msg,
                "events": events,
            }

        recalled = ""
        if hybrid_memory is not None:
            latest_user = next(
                (t.text for t in reversed(turns) if t.role == "user" and t.text),
                "",
            )
            recalled = hybrid_memory.build_recall_context(latest_user)

        active_ctx = ""
        active_tool = executor.registry.get("get_active_window")
        if active_tool is not None:
            try:
                aw = active_tool.fn()
                if isinstance(aw, dict) and aw.get("title"):
                    active_ctx = f"{aw.get('process_name', 'App')} — {str(aw.get('title'))[:100]}"
            except Exception:  # noqa: BLE001, S110
                pass

        system_prompt = build_system_prompt(
            memory,
            voice_mode=bool(state.get("voice_mode", False)),
            recalled_context=recalled,
            active_window_context=active_ctx,
        )
        assistant_turn = provider.complete(
            system_instruction=system_prompt,
            history=turns,
            registry=executor.registry,
        )

        updated_history = list(state["history"]) + [assistant_turn.model_dump()]
        if assistant_turn.thought_summary:
            events.append(
                AgentEvent(
                    kind="thought",
                    summary=assistant_turn.thought_summary,
                ).model_dump()
            )

        if not assistant_turn.tool_calls:
            return {
                "history": updated_history,
                "pending_calls": [],
                "final_text": assistant_turn.text,
                "events": events,
            }

        return {
            "history": updated_history,
            "pending_calls": [tc.model_dump() for tc in assistant_turn.tool_calls],
            "events": events,
        }

    def route_after_reason(state: AgentGraphState) -> str:
        return "gate" if state.get("pending_calls") else END

    def gate_node(state: AgentGraphState) -> dict[str, Any]:
        """Pure permission-check node so LangGraph interrupts never duplicate side effects."""
        gated: list[dict[str, Any]] = []
        for raw_call in state.get("pending_calls", []):
            call = ToolCallRequest.model_validate(raw_call)
            try:
                spec, validated_args, check = executor.prepare_and_check(
                    call.name, call.arguments
                )
            except ValidationError:
                # Let execute_node surface validation error cleanly to the model
                gated.append(
                    {
                        "call": call.model_dump(),
                        "decision": "validation_error",
                        "approved": False,
                        "reason": "Invalid tool arguments",
                    }
                )
                continue

            if check.decision == PolicyDecision.BLOCK:
                gated.append(
                    {
                        "call": call.model_dump(),
                        "decision": "block",
                        "approved": False,
                        "reason": check.reason,
                    }
                )
            elif check.decision == PolicyDecision.ALLOW:
                gated.append(
                    {
                        "call": call.model_dump(),
                        "decision": "allow",
                        "approved": True,
                        "reason": check.reason,
                    }
                )
            else:
                # Pause graph execution and request explicit human authorization
                resume_value = interrupt(
                    {
                        "call_id": call.id,
                        "tool_name": call.name,
                        "arguments": validated_args,
                        "risk_tier": spec.risk_tier.value if spec else "confirm_required",
                        "reason": check.reason,
                    }
                )
                is_approved = bool(
                    resume_value.get("approved")
                    if isinstance(resume_value, dict)
                    else resume_value
                )
                gated.append(
                    {
                        "call": call.model_dump(),
                        "decision": "confirm",
                        "approved": is_approved,
                        "reason": check.reason,
                    }
                )

        return {"gated_calls": gated}

    def execute_node(state: AgentGraphState) -> dict[str, Any]:
        """Execute approved/allowed tool calls and feed results back into conversation history."""
        session_id = state["session_id"]
        results: list[ToolCallResultItem] = []
        events = list(state.get("events", []))

        for entry in state.get("gated_calls", []):
            call = ToolCallRequest.model_validate(entry["call"])
            decision = entry["decision"]
            approved = bool(entry["approved"])

            events.append(
                AgentEvent(
                    kind="tool_call",
                    tool_name=call.name,
                    summary=f"{call.name}({call.arguments})",
                ).model_dump()
            )

            if decision == "confirm" and not approved:
                outcome = executor.record_denial(
                    session_id=session_id,
                    tool_name=call.name,
                    arguments=call.arguments,
                    reason="User denied permission to run this action.",
                )
                events.append(
                    AgentEvent(
                        kind="approval_denied",
                        tool_name=call.name,
                        summary=outcome.error or "Denied",
                        ok=False,
                    ).model_dump()
                )
            else:
                outcome = executor.execute(
                    call.name,
                    call.arguments,
                    session_id=session_id,
                    approved=approved,
                )
                event_kind = (
                    "policy_blocked" if outcome.blocked else "tool_result"
                )
                is_cmd_err = (
                    outcome.ok
                    and isinstance(outcome.data, dict)
                    and outcome.data.get("exit_code", 0) != 0
                )
                if is_cmd_err:
                    stderr_preview = str(outcome.data.get("stderr") or "").splitlines()
                    detail = stderr_preview[0][:100] if stderr_preview else "non-zero exit"
                    summary_txt = f"exit_code={outcome.data['exit_code']} ({detail})"
                elif outcome.ok:
                    summary_txt = "OK"
                else:
                    summary_txt = outcome.error or "Tool failed"

                events.append(
                    AgentEvent(
                        kind=event_kind,
                        tool_name=call.name,
                        summary=summary_txt,
                        undo_id=outcome.undo_id,
                        ok=outcome.ok and not is_cmd_err,
                    ).model_dump()
                )

            results.append(
                ToolCallResultItem(
                    call_id=call.id,
                    name=call.name,
                    payload=outcome.to_model_payload(),
                )
            )

        tool_turn = ConversationTurn(role="tool", tool_results=results)
        updated_history = list(state["history"]) + [tool_turn.model_dump()]

        return {
            "history": updated_history,
            "pending_calls": [],
            "gated_calls": [],
            "step_count": state["step_count"] + 1,
            "events": events,
        }

    workflow = StateGraph(AgentGraphState)
    workflow.add_node("reason", reason_node)
    workflow.add_node("gate", gate_node)
    workflow.add_node("execute", execute_node)

    workflow.add_edge(START, "reason")
    workflow.add_conditional_edges("reason", route_after_reason, ["gate", END])
    workflow.add_edge("gate", "execute")
    workflow.add_edge("execute", "reason")

    saver = checkpointer or MemorySaver()
    return workflow.compile(checkpointer=saver)
