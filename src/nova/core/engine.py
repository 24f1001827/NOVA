"""High-level NovaEngine session controller bridging CLI/Voice/GUI frontends to the core."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from nova.agent.graph import build_agent_graph
from nova.agent.providers import LLMProvider, build_provider
from nova.agent.state import AgentEvent, ConversationTurn
from nova.config import NovaSettings, load_settings
from nova.core.executor import SafeToolExecutor
from nova.core.registry import ToolRegistry
from nova.core.types import PendingApproval
from nova.memory.db import NovaDatabase
from nova.memory.preferences import StructuredMemoryStore
from nova.memory.semantic import HybridMemoryEngine
from nova.memory.tasks import TaskPersistenceStore
from nova.security.audit import AuditLogger
from nova.security.permissions import PermissionGate
from nova.security.undo import UndoManager
from nova.tools import build_default_registry


@dataclass
class EngineTurnResult:
    """Result returned to a frontend after submitting user input or an approval decision."""

    status: LiteralStatus
    reply_text: str = ""
    pending_approval: PendingApproval | None = None
    events: list[AgentEvent] = field(default_factory=list)


LiteralStatus = str  # "completed" | "awaiting_approval"


class NovaEngine:
    """Self-contained NOVA runtime orchestrating memory, safety, tools, and LangGraph."""

    def __init__(
        self,
        settings: NovaSettings | None = None,
        *,
        provider: LLMProvider | None = None,
        registry: ToolRegistry | None = None,
    ) -> None:
        self.settings = settings or load_settings()
        self.db = NovaDatabase(self.settings.db_path)
        self.audit = AuditLogger(self.db)
        self.undo = UndoManager(self.db)
        self.memory = StructuredMemoryStore(self.db)
        self.tasks = TaskPersistenceStore(self.db)
        self.hybrid_memory = HybridMemoryEngine(
            self.db,
            gemini_api_key=self.settings.gemini_api_key,
            use_cloud_embeddings=False,
        )
        self.gate = PermissionGate(
            auto_approve_reversible=self.settings.auto_approve_reversible
        )
        self.registry = registry or build_default_registry(
            memory=self.memory,
            hybrid_memory=self.hybrid_memory,
            undo=self.undo,
            settings=self.settings,
        )
        self.executor = SafeToolExecutor(
            registry=self.registry,
            gate=self.gate,
            audit=self.audit,
            undo=self.undo,
        )
        self._provider = provider
        self._checkpointer = MemorySaver()
        self._graph: Any | None = None

        self.session_id = f"sess_{uuid.uuid4().hex[:10]}"
        self._history: list[dict[str, Any]] = []
        self._active_thread_id: str | None = None
        self._active_task_id: str | None = None
        self._turn_start_ts: float = 0.0

    @property
    def provider(self) -> LLMProvider:
        if self._provider is None:
            self._provider = build_provider(self.settings)
        return self._provider

    @property
    def graph(self) -> Any:
        if self._graph is None:
            self._graph = build_agent_graph(
                provider=self.provider,
                executor=self.executor,
                memory=self.memory,
                hybrid_memory=self.hybrid_memory,
                checkpointer=self._checkpointer,
            )
        return self._graph

    def reload_runtime_settings(self) -> None:
        """Rebuild cached LLM provider, LangGraph closure, and PermissionGate after settings change."""
        self._provider = None
        self._graph = None
        self.gate.auto_approve_reversible = self.settings.auto_approve_reversible

    def list_recoverable_tasks(self, limit: int = 10) -> list[dict[str, Any]]:
        """List unfinished tasks persisted in SQLite from before a crash or backend restart."""
        return self.tasks.list_recoverable_tasks(limit=limit)

    def recover_interrupted_task(self, task_id: str) -> EngineTurnResult:
        """Resume an unfinished task after a backend restart without repeating completed steps."""
        task = self.tasks.get_task(task_id)
        if task is None:
            raise ValueError(f"Task '{task_id}' not found in persistent task store.")
        completed = task.get("steps_completed", [])
        resume_prompt = (
            f"Resume interrupted objective: {task['user_objective']}\n"
            f"Already completed steps (do NOT duplicate): {', '.join(completed) if completed else 'none'}."
        )
        self.tasks.update_task(task_id, status="recovered")
        return self.submit_objective(resume_prompt)

    def reset_conversation(self) -> None:
        """Clear working conversation history while keeping persistent SQLite memory."""
        self._history.clear()
        self._active_thread_id = None
        self.session_id = f"sess_{uuid.uuid4().hex[:10]}"

    def submit_objective(self, user_text: str, *, voice_mode: bool = False) -> EngineTurnResult:
        """Start a new user turn and run until completion or a human approval checkpoint."""
        thread_id = f"{self.session_id}_{uuid.uuid4().hex[:8]}"
        task_id = f"task_{uuid.uuid4().hex[:10]}"
        self._active_thread_id = thread_id
        self._active_task_id = task_id
        self._turn_start_ts = time.perf_counter()
        self.tasks.start_task(
            task_id=task_id,
            session_id=self.session_id,
            thread_id=thread_id,
            user_objective=user_text.strip(),
        )

        user_turn = ConversationTurn(role="user", text=user_text.strip())
        initial_history = list(self._history) + [user_turn.model_dump()]

        initial_state = {
            "session_id": self.session_id,
            "voice_mode": voice_mode,
            "history": initial_history,
            "step_count": 0,
            "max_steps": self.settings.max_steps,
            "pending_calls": [],
            "gated_calls": [],
            "final_text": "",
            "events": [],
        }
        config = {"configurable": {"thread_id": thread_id}}
        self.graph.invoke(initial_state, config=config)
        return self._inspect_graph_state(config)

    def resume_approval(self, *, approved: bool) -> EngineTurnResult:
        """Resume a paused permission checkpoint with the user's yes/no decision."""
        if not self._active_thread_id:
            raise RuntimeError("No pending approval checkpoint is active.")
        config = {"configurable": {"thread_id": self._active_thread_id}}
        self.graph.invoke(Command(resume={"approved": approved}), config=config)
        return self._inspect_graph_state(config)

    def _inspect_graph_state(self, config: dict[str, Any]) -> EngineTurnResult:
        snapshot = self.graph.get_state(config)
        values = snapshot.values or {}
        events = [AgentEvent.model_validate(e) for e in values.get("events", [])]

        # Check if paused at a LangGraph interrupt()
        for task in getattr(snapshot, "tasks", ()) or ():
            interrupts = getattr(task, "interrupts", ()) or ()
            if interrupts:
                payload = interrupts[0].value
                pending = PendingApproval.model_validate(payload)
                if self._active_task_id:
                    self.tasks.update_task(
                        self._active_task_id,
                        status="awaiting_approval",
                        pending_approval=pending.model_dump(),
                    )
                return EngineTurnResult(
                    status="awaiting_approval",
                    pending_approval=pending,
                    events=events,
                )

        # Graph finished this turn; persist updated conversation history & record episode
        self._history = list(values.get("history", self._history))
        self._active_thread_id = None
        reply_text = values.get("final_text", "")

        latest_user = next(
            (
                item.get("text", "")
                for item in reversed(self._history)
                if item.get("role") == "user" and item.get("text")
            ),
            "",
        )
        tools_used = [
            ev.tool_name
            for ev in events
            if ev.kind == "tool_call" and ev.tool_name
        ]
        if self._active_task_id:
            self.tasks.update_task(
                self._active_task_id,
                status="completed",
                steps_completed=tools_used,
                pending_approval=None,
            )
            self._active_task_id = None

        # Auto-record meaningful task episodes (any tool-using turn or substantive exchange)
        if latest_user and (tools_used or len(reply_text) >= 40):
            self.hybrid_memory.record_episode(
                session_id=self.session_id,
                user_objective=str(latest_user),
                tools_used=tools_used,
                outcome_summary=reply_text[:400],
            )

        # Structured 9-field observability trace with tokens, cost, verification & recovery
        elapsed_ms = (
            (time.perf_counter() - self._turn_start_ts) * 1000.0
            if self._turn_start_ts > 0
            else 0.0
        )
        escalations = sum(
            1 for ev in events if ev.kind in {"approval_denied", "policy_blocked"}
        )
        perm_decisions = [
            f"{ev.tool_name}:{ev.kind}"
            for ev in events
            if ev.kind in {"tool_result", "policy_blocked", "approval_denied"} and ev.tool_name
        ]
        # Aggregate tokens & failover recovery from assistant turns generated in this objective
        in_tokens = 0
        out_tokens = 0
        recovery_used = False
        for item in reversed(self._history):
            if item.get("role") == "user":
                break
            if item.get("role") == "assistant":
                in_tokens += int(item.get("input_tokens", 0) or 0)
                out_tokens += int(item.get("output_tokens", 0) or 0)
                if item.get("failover_used"):
                    recovery_used = True

        provider_label = (
            f"{self._provider.provider_name}/{self._provider.model_name}"
            if self._provider is not None
            else self.settings.provider
        )
        ver_status = (
            "passed"
            if tools_used and all(ev.ok for ev in events if ev.kind == "tool_result")
            else ("failed" if tools_used else "not_applicable")
        )
        if latest_user:
            self.audit.log_request_trace(
                request_id=f"req_{uuid.uuid4().hex[:10]}",
                session_id=self.session_id,
                user_intent=str(latest_user),
                plan_summary=f"{len(tools_used)} step(s): {', '.join(tools_used[:5])}"
                if tools_used
                else "Direct response",
                provider_used=provider_label,
                tools_called=tools_used,
                permission_decisions=perm_decisions,
                permission_escalations=escalations,
                verification_status=ver_status,
                recovery_attempted=recovery_used,
                recovery_succeeded=recovery_used,
                input_tokens=in_tokens,
                output_tokens=out_tokens,
                status="completed",
                total_latency_ms=elapsed_ms,
            )

        return EngineTurnResult(
            status="completed",
            reply_text=reply_text,
            events=events,
        )
