"""Tests for Phase 4 Layered Memory: FTS5 + vector hybrid recall, episode logging, and editing."""

from __future__ import annotations

from pathlib import Path

from nova.agent.state import ConversationTurn, ToolCallRequest
from nova.config import NovaSettings
from nova.core.engine import NovaEngine
from nova.core.registry import ToolRegistry
from nova.memory.db import NovaDatabase
from nova.memory.semantic import HybridMemoryEngine


class _CapturePromptProvider:
    """Mock LLM capturing the exact dynamic system prompt built per turn."""

    provider_name = "mock"
    model_name = "prompt-capture"

    def __init__(self, responses: list[ConversationTurn]) -> None:
        self._responses = list(responses)
        self.seen_system_prompts: list[str] = []

    def complete(
        self,
        *,
        system_instruction: str,
        history: list[ConversationTurn],
        registry: ToolRegistry,
    ) -> ConversationTurn:
        del history, registry
        self.seen_system_prompts.append(system_instruction)
        return self._responses.pop(0)


def test_hybrid_memory_saves_searches_and_deletes_facts_and_episodes(tmp_path: Path) -> None:
    db = NovaDatabase(tmp_path / "mem.sqlite3")
    mem = HybridMemoryEngine(db, use_cloud_embeddings=False)

    f1 = mem.save_fact(
        topic="Tax Documents",
        fact="All 2026 tax return PDFs are archived in Documents/Taxes_2026.",
        category="files",
    )
    mem.save_fact(
        topic="Coffee Order",
        fact="Prefers iced oat latte with no sugar.",
        category="personal",
    )
    mem.record_episode(
        session_id="s1",
        user_objective="Organize my downloaded invoice PDFs into Taxes_2026",
        tools_used=["get_recent_downloads", "move_or_rename_files"],
        outcome_summary="Moved 4 invoice PDFs from Downloads into Documents/Taxes_2026.",
    )

    # Hybrid search recalls both the relevant semantic fact and past episode
    hits = mem.search("Where did I archive my tax invoices?")
    assert hits["facts"]
    assert hits["facts"][0]["topic"] == "Tax Documents"
    assert hits["episodes"]
    assert "Taxes_2026" in hits["episodes"][0]["outcome_summary"]

    # Deleting a fact removes it from both base table and FTS5 index
    assert mem.delete_fact(f1["id"]) is True
    after_delete = mem.search("Tax Documents")
    assert all(f["id"] != f1["id"] for f in after_delete["facts"])


def test_engine_auto_records_episode_and_injects_recall_in_new_session(tmp_path: Path) -> None:
    settings = NovaSettings(_env_file=None, data_dir=tmp_path / ".nova_data")

    # Session 1: NOVA saves a semantic fact and runs a tool
    p1 = _CapturePromptProvider(
        [
            ConversationTurn(
                role="assistant",
                tool_calls=[
                    ToolCallRequest(
                        id="f1",
                        name="save_memory_fact",
                        arguments={
                            "topic": "Document Assistant Retrieval Bug",
                            "fact": "BM25 chunk size was set to 2048 causing missed citations.",
                            "category": "work",
                        },
                    )
                ],
            ),
            ConversationTurn(
                role="assistant",
                text="Saved the Document Assistant retrieval bug context for next time.",
            ),
        ]
    )
    engine_1 = NovaEngine(settings, provider=p1)
    res_1 = engine_1.submit_objective(
        "Remember that Document Assistant had a retrieval bug due to 2048 chunk size."
    )
    assert res_1.status == "completed"
    assert len(engine_1.hybrid_memory.list_recent_episodes()) == 1

    # Session 2 (brand-new NovaEngine instance simulating a restart days later!):
    p2 = _CapturePromptProvider(
        [
            ConversationTurn(
                role="assistant",
                text="Last time we noted the Document Assistant retrieval bug with 2048 chunk size.",
            )
        ]
    )
    engine_2 = NovaEngine(settings, provider=p2)
    res_2 = engine_2.submit_objective("Let's continue fixing the Document Assistant retrieval bug.")
    assert res_2.status == "completed"

    # Verify NOVA automatically injected the recalled fact & episode into Session 2's system prompt!
    injected_prompt = p2.seen_system_prompts[0]
    assert "Relevant Recalled Memory" in injected_prompt
    assert "2048 chunk size" in injected_prompt or "2048" in injected_prompt
