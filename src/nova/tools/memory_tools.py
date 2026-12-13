"""Agent-callable structured, semantic, episodic, and undo memory tools."""

from __future__ import annotations

from typing import Any

from nova.core.registry import ToolRegistry
from nova.core.types import RiskTier
from nova.memory.preferences import StructuredMemoryStore
from nova.memory.semantic import HybridMemoryEngine
from nova.security.undo import UndoManager


def register_memory_and_undo_tools(
    registry: ToolRegistry,
    *,
    memory: StructuredMemoryStore,
    hybrid_memory: HybridMemoryEngine | None = None,
    undo: UndoManager,
) -> None:
    """Register structured preference, project-state, semantic/episodic recall, and rollback tools."""

    @registry.tool(risk=RiskTier.REVERSIBLE, category="memory")
    def remember_preference(key: str, value: str) -> dict[str, Any]:
        """Store or update a persistent user preference, workflow rule, or shortcut alias.

        Args:
            key: Short identifier such as 'preferred_browser' or 'downloads_archive_folder'.
            value: Preference value or rule description.
        """
        return memory.set_preference(key, value)

    @registry.tool(risk=RiskTier.READ_ONLY, category="memory")
    def recall_preferences() -> dict[str, Any]:
        """Retrieve all saved user preferences and workflow shortcuts."""
        return {"preferences": memory.list_preferences()}

    @registry.tool(risk=RiskTier.REVERSIBLE, category="memory")
    def save_project_context(
        name: str,
        working_directory: str,
        status: str = "in_progress",
        last_known_task: str = "",
        notes: str = "",
    ) -> dict[str, Any]:
        """Save or update structured state for an ongoing user project.

        Args:
            name: Human-readable project name (e.g., 'Document Assistant').
            working_directory: Path to the project root folder.
            status: Current status ('in_progress', 'paused', 'completed').
            last_known_task: What the user was most recently working on.
            notes: Important context or known issues.
        """
        return memory.upsert_project(
            name=name,
            working_directory=working_directory,
            status=status,
            last_known_task=last_known_task,
            notes=notes,
        )

    @registry.tool(risk=RiskTier.READ_ONLY, category="memory")
    def list_saved_projects() -> dict[str, Any]:
        """List all structured project records stored in NOVA's memory."""
        projects = memory.list_projects()
        return {"count": len(projects), "projects": projects}

    @registry.tool(risk=RiskTier.REVERSIBLE, category="memory")
    def save_memory_fact(
        topic: str,
        fact: str,
        category: str = "general",
    ) -> dict[str, Any]:
        """Store a durable personal note, workflow fact, or folder location in semantic memory.

        Args:
            topic: Short subject label (e.g., 'Tax Documents', 'Router Admin', 'Resume Path').
            fact: The factual information to remember for future recall.
            category: Optional tag such as 'general', 'files', 'work', or 'personal'.
        """
        if hybrid_memory is None:
            raise RuntimeError("Semantic memory engine is not initialized.")
        return hybrid_memory.save_fact(topic=topic, fact=fact, category=category)

    @registry.tool(risk=RiskTier.READ_ONLY, category="memory")
    def search_memory(query: str, limit: int = 5) -> dict[str, Any]:
        """Search NOVA's episodic task history and saved semantic facts using hybrid keyword + vector recall.

        Args:
            query: Natural-language query about past tasks, moved files, or saved notes.
            limit: Maximum number of facts and episodes to return.
        """
        if hybrid_memory is None:
            raise RuntimeError("Semantic memory engine is not initialized.")
        return hybrid_memory.search(query=query, limit=limit)

    @registry.tool(risk=RiskTier.REVERSIBLE, category="memory")
    def forget_memory(memory_type: str, identifier: str) -> dict[str, Any]:
        """Remove an outdated preference, project record, or semantic fact ID from NOVA's memory.

        Args:
            memory_type: One of 'preference', 'project', or 'fact'.
            identifier: Preference key, project name, or numeric fact ID to delete.
        """
        kind = memory_type.strip().lower()
        if kind == "preference":
            removed = memory.delete_preference(identifier)
            return {"deleted": removed, "memory_type": kind, "identifier": identifier}
        if kind == "project":
            removed = memory.delete_project(identifier)
            return {"deleted": removed, "memory_type": kind, "identifier": identifier}
        if kind == "fact":
            if hybrid_memory is None:
                raise RuntimeError("Semantic memory engine is not initialized.")
            fact_id = int(identifier.strip().lstrip("#"))
            removed = hybrid_memory.delete_fact(fact_id)
            return {"deleted": removed, "memory_type": kind, "identifier": fact_id}
        raise ValueError("memory_type must be 'preference', 'project', or 'fact'.")

    @registry.tool(risk=RiskTier.REVERSIBLE, category="safety")
    def undo_last_action() -> dict[str, Any]:
        """Deterministically roll back the most recent reversible action performed by NOVA."""
        return undo.undo_latest()
