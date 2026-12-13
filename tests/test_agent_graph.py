"""End-to-end tests for NOVA's LangGraph state machine, human approval interrupts, and Gemini steps."""

from __future__ import annotations

from pathlib import Path

from nova.agent.providers import GeminiInteractionsProvider
from nova.agent.state import ConversationTurn, ToolCallRequest
from nova.config import NovaSettings
from nova.core.engine import NovaEngine
from nova.core.registry import ToolRegistry


class ScriptedLLMProvider:
    """Deterministic mock LLM provider replaying scripted assistant turns."""

    provider_name = "mock"
    model_name = "scripted-v1"

    def __init__(self, turns: list[ConversationTurn]) -> None:
        self._turns = list(turns)
        self.seen_histories: list[list[ConversationTurn]] = []

    def complete(
        self,
        *,
        system_instruction: str,
        history: list[ConversationTurn],
        registry: ToolRegistry,
    ) -> ConversationTurn:
        self.seen_histories.append(list(history))
        if not self._turns:
            return ConversationTurn(role="assistant", text="Done.")
        return self._turns.pop(0)


def test_langgraph_multi_step_and_memory_persistence(tmp_path: Path) -> None:
    settings = NovaSettings(data_dir=tmp_path / ".nova_data")
    workspace = tmp_path / "demo_dir"
    workspace.mkdir()
    (workspace / "notes.txt").write_text("Buy milk and finish NOVA Phase 1", encoding="utf-8")

    scripted = ScriptedLLMProvider(
        [
            ConversationTurn(
                role="assistant",
                thought_summary="Let me inspect the demo directory and save user preference.",
                tool_calls=[
                    ToolCallRequest(
                        id="c1",
                        name="list_directory",
                        arguments={"directory": str(workspace)},
                    ),
                    ToolCallRequest(
                        id="c2",
                        name="remember_preference",
                        arguments={"key": "notes_folder", "value": str(workspace)},
                    ),
                ],
            ),
            ConversationTurn(
                role="assistant",
                text="Found notes.txt and saved your notes_folder preference.",
            ),
        ]
    )

    engine = NovaEngine(settings, provider=scripted)
    result = engine.submit_objective("Check demo_dir and remember it as my notes folder.")

    assert result.status == "completed"
    assert "notes.txt" in result.reply_text
    assert engine.memory.get_preference("notes_folder") == str(workspace)
    assert len(engine.audit.list_recent()) == 2


def test_langgraph_human_approval_interrupt_approve_and_deny(tmp_path: Path) -> None:
    settings = NovaSettings(data_dir=tmp_path / ".nova_data")

    # Scenario A: User DENIES a CONFIRM_REQUIRED shell command
    deny_provider = ScriptedLLMProvider(
        [
            ConversationTurn(
                role="assistant",
                tool_calls=[
                    ToolCallRequest(
                        id="cmd_1",
                        name="run_shell_command",
                        arguments={
                            "command": "Write-Output 'hello'",
                            "working_directory": str(tmp_path),
                        },
                    )
                ],
            ),
            ConversationTurn(
                role="assistant",
                text="Understood, I cancelled running the command.",
            ),
        ]
    )
    engine_deny = NovaEngine(settings, provider=deny_provider)
    paused = engine_deny.submit_objective("Run a test PowerShell echo.")
    assert paused.status == "awaiting_approval"
    assert paused.pending_approval is not None
    assert paused.pending_approval.tool_name == "run_shell_command"

    resumed_deny = engine_deny.resume_approval(approved=False)
    assert resumed_deny.status == "completed"
    assert "cancelled" in resumed_deny.reply_text
    recent_audit = engine_deny.audit.list_recent(limit=1)[0]
    assert recent_audit["status"] == "denied"

    # Scenario B: User APPROVES a CONFIRM_REQUIRED shell command
    approve_provider = ScriptedLLMProvider(
        [
            ConversationTurn(
                role="assistant",
                tool_calls=[
                    ToolCallRequest(
                        id="cmd_2",
                        name="run_shell_command",
                        arguments={
                            "command": "Write-Output 'NOVA_OK'",
                            "working_directory": str(tmp_path),
                        },
                    )
                ],
            ),
            ConversationTurn(
                role="assistant",
                text="The command ran and printed NOVA_OK.",
            ),
        ]
    )
    engine_ok = NovaEngine(settings, provider=approve_provider)
    paused_2 = engine_ok.submit_objective("Echo NOVA_OK in PowerShell.")
    assert paused_2.status == "awaiting_approval"

    resumed_ok = engine_ok.resume_approval(approved=True)
    assert resumed_ok.status == "completed"
    # Verify tool output was actually passed to the second LLM call
    second_call_history = approve_provider.seen_histories[1]
    tool_turn = second_call_history[-1]
    assert tool_turn.role == "tool"
    assert tool_turn.tool_results[0].payload["ok"] is True
    assert "NOVA_OK" in tool_turn.tool_results[0].payload["data"]["stdout"]


def test_gemini_interactions_steps_serialization_preserves_thought_signatures() -> None:
    raw_steps = [
        {"type": "thought", "signature": "sig_xyz_123"},
        {
            "type": "function_call",
            "id": "fc_99",
            "name": "get_system_status",
            "arguments": {},
        },
    ]
    history = [
        ConversationTurn(role="user", text="How is my laptop doing?"),
        ConversationTurn(
            role="assistant",
            tool_calls=[ToolCallRequest(id="fc_99", name="get_system_status", arguments={})],
            gemini_raw_steps=raw_steps,
        ),
    ]
    serialized = GeminiInteractionsProvider._to_gemini_steps(history)
    assert serialized[0]["type"] == "user_input"
    assert serialized[1] == {"type": "thought", "signature": "sig_xyz_123"}
    assert serialized[2]["type"] == "function_call"
    assert serialized[2]["id"] == "fc_99"
