"""Integration tests for filesystem tools and deterministic SQLite undo rollback."""

from __future__ import annotations

from pathlib import Path

from nova.core.executor import SafeToolExecutor
from nova.core.registry import ToolRegistry
from nova.memory.db import NovaDatabase
from nova.security.audit import AuditLogger
from nova.security.permissions import PermissionGate
from nova.security.undo import UndoManager
from nova.tools.filesystem import register_filesystem_tools


def test_filesystem_move_create_and_deterministic_undo(tmp_path: Path) -> None:
    db = NovaDatabase(tmp_path / "nova.sqlite3")
    audit = AuditLogger(db)
    undo = UndoManager(db)
    gate = PermissionGate(auto_approve_reversible=True)
    registry = ToolRegistry()
    register_filesystem_tools(registry)

    executor = SafeToolExecutor(registry=registry, gate=gate, audit=audit, undo=undo)

    # Create dummy source files
    inbox = tmp_path / "Inbox"
    inbox.mkdir()
    f1 = inbox / "invoice_jan.txt"
    f2 = inbox / "invoice_feb.txt"
    f1.write_text("January invoice total: 1200", encoding="utf-8")
    f2.write_text("February invoice total: 1450", encoding="utf-8")

    # 1. Search and read document
    search_res = executor.execute(
        "search_files",
        {"query": "invoice", "directory": str(inbox)},
        session_id="t1",
    )
    assert search_res.ok
    assert len(search_res.data["matches"]) == 2

    read_res = executor.execute(
        "read_document_text",
        {"path": str(f1)},
        session_id="t1",
    )
    assert read_res.ok
    assert "1200" in read_res.data["content"]

    # 2. Create Archive folder (reversible)
    archive = tmp_path / "Archive_2026"
    mkdir_res = executor.execute(
        "create_folder",
        {"path": str(archive)},
        session_id="t1",
    )
    assert mkdir_res.ok
    assert mkdir_res.undo_id is not None
    assert archive.is_dir()

    # 3. Move both files into Archive_2026 (reversible)
    move_res = executor.execute(
        "move_or_rename_files",
        {
            "moves": [
                {"source": str(f1), "destination": str(archive)},
                {"source": str(f2), "destination": str(archive / "feb_renamed.txt")},
            ]
        },
        session_id="t1",
    )
    assert move_res.ok
    assert move_res.undo_id is not None
    assert not f1.exists()
    assert not f2.exists()
    assert (archive / "invoice_jan.txt").exists()
    assert (archive / "feb_renamed.txt").exists()

    # 4. Undo latest action -> both files return to original names & folder!
    rollback_1 = undo.undo_latest()
    assert "Restored 2 item(s)" in rollback_1["rollback_result"]
    assert f1.exists()
    assert f2.exists()
    assert not (archive / "invoice_jan.txt").exists()

    # 5. Undo next action -> empty Archive_2026 folder is cleanly removed!
    rollback_2 = undo.undo_latest()
    assert "Removed empty created folder" in rollback_2["rollback_result"]
    assert not archive.exists()
