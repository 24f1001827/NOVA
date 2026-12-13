"""High-level NovaEngine session controller bridging CLI/Voice/GUI frontends to the core."""

from __future__ import annotations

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

    def reset_conversation(self) -> None:
        """Clear working conversation history while keeping persistent SQLite memory."""
        self._history.clear()
        self._active_thread_id = None
        self.session_id = f"sess_{uuid.uuid4().hex[:10]}"

    def submit_objective(self, user_text: str, *, voice_mode: bool = False) -> EngineTurnResult:
        """Start a new user turn and run until completion or a human approval checkpoint."""
        thread_id = f"{self.session_id}_{uuid.uuid4().hex[:8]}"
        self._active_thread_id = thread_id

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
        # Auto-record meaningful task episodes (any tool-using turn or substantive exchange)
        if latest_user and (tools_used or len(reply_text) >= 40):
            self.hybrid_memory.record_episode(
                session_id=self.session_id,
                user_objective=str(latest_user),
                tools_used=tools_used,
                outcome_summary=reply_text[:400],
            )

        return EngineTurnResult(
            status="completed",
            reply_text=reply_text,
            events=events,
        )
