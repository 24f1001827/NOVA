"""Unit tests for ToolRegistry schema generation and PermissionGate security enforcement."""

from __future__ import annotations

from pathlib import Path

from nova.core.executor import SafeToolExecutor
from nova.core.registry import ToolRegistry
from nova.core.types import RiskTier
from nova.memory.db import NovaDatabase
from nova.security.audit import AuditLogger
from nova.security.permissions import PermissionGate, PolicyDecision
from nova.security.undo import UndoManager


def test_registry_exports_gemini_and_groq_schemas() -> None:
    registry = ToolRegistry()

    @registry.tool(risk=RiskTier.READ_ONLY, category="demo")
    def sample_search(query: str, max_items: int = 10, filter_ext: str | None = None) -> dict:
        """Search items by query.

        Args:
            query: Search keywords.
            max_items: Maximum items to return.
            filter_ext: Optional extension filter.
        """
        return {"query": query, "max_items": max_items, "filter_ext": filter_ext}

    gem_tools = registry.gemini_tools()
    groq_tools = registry.groq_tools()

    assert len(gem_tools) == 1
    assert gem_tools[0]["type"] == "function"
    assert gem_tools[0]["name"] == "sample_search"
    assert gem_tools[0]["parameters"]["required"] == ["query"]
    assert (
        gem_tools[0]["parameters"]["properties"]["query"]["description"]
        == "Search keywords."
    )

    assert len(groq_tools) == 1
    assert groq_tools[0]["function"]["name"] == "sample_search"


def test_permission_gate_blocks_secrets_os_roots_and_destructive_commands(
    tmp_path: Path,
) -> None:
    db = NovaDatabase(tmp_path / "test.sqlite3")
    audit = AuditLogger(db)
    undo = UndoManager(db)
    gate = PermissionGate(auto_approve_reversible=True)
    registry = ToolRegistry()

    @registry.tool(risk=RiskTier.READ_ONLY)
    def read_any(path: str) -> str:
        return Path(path).read_text(encoding="utf-8")

    @registry.tool(risk=RiskTier.REVERSIBLE)
    def write_any(path: str) -> str:
        return path

    @registry.tool(risk=RiskTier.CONFIRM_REQUIRED)
    def run_cmd(command: str) -> str:
        return command

    executor = SafeToolExecutor(registry=registry, gate=gate, audit=audit, undo=undo)

    # 1. Reading a .env secret file must be hard-blocked
    secret_env = tmp_path / ".env"
    secret_env.write_text("GEMINI_API_KEY=secret", encoding="utf-8")
    env_outcome = executor.execute("read_any", {"path": str(secret_env)}, session_id="s1")
    assert not env_outcome.ok
    assert env_outcome.blocked

    # .env.example template IS allowed
    example_env = tmp_path / ".env.example"
    example_env.write_text("GEMINI_API_KEY=placeholder", encoding="utf-8")
    ex_outcome = executor.execute("read_any", {"path": str(example_env)}, session_id="s1")
    assert ex_outcome.ok

    # 2. Mutating C:\Windows must be hard-blocked even if approved=True
    win_outcome = executor.execute(
        "write_any",
        {"path": r"C:\Windows\System32\evil.dll"},
        session_id="s1",
        approved=True,
    )
    assert not win_outcome.ok
    assert win_outcome.blocked

    # 3. Destructive shell command must be hard-blocked before confirmation
    spec = registry.get("run_cmd")
    assert spec is not None
    cmd_check = gate.evaluate(spec, {"command": "format C: /q"})
    assert cmd_check.decision == PolicyDecision.BLOCK

    # 4. Normal shell command requires explicit confirmation
    safe_cmd_outcome = executor.execute(
        "run_cmd", {"command": "Get-Date"}, session_id="s1", approved=False
    )
    assert not safe_cmd_outcome.ok
    assert "confirmation required" in (safe_cmd_outcome.error or "").lower()
