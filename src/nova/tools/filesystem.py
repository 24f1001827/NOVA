"""Filesystem inspection, search, document reading, and reversible organization tools."""

from __future__ import annotations

import os
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from pypdf import PdfReader

from nova.core.registry import ToolRegistry
from nova.core.types import RiskTier, ToolResultWithUndo, UndoRecord

_FOLDER_SHORTCUTS = {
    "downloads": Path.home() / "Downloads",
    "desktop": Path.home() / "Desktop",
    "documents": Path.home() / "Documents",
    "pictures": Path.home() / "Pictures",
    "videos": Path.home() / "Videos",
    "music": Path.home() / "Music",
    "home": Path.home(),
}

_SKIP_SEARCH_DIRS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "AppData",
    "$RECYCLE.BIN",
}


def resolve_user_path(raw_path: str) -> Path:
    """Resolve user-friendly folder names ('Downloads', '~') and relative paths."""
    cleaned = raw_path.strip()
    shortcut = _FOLDER_SHORTCUTS.get(cleaned.lower())
    if shortcut is not None:
        return shortcut.resolve()
    return Path(cleaned).expanduser().resolve()


def _human_size(num_bytes: int) -> str:
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024.0 or unit == "TB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024.0
    return f"{num_bytes} B"


def register_filesystem_tools(registry: ToolRegistry) -> None:
    """Register all filesystem & document tools onto the provided registry."""

    @registry.tool(risk=RiskTier.READ_ONLY, category="filesystem")
    def list_directory(
        directory: str = ".",
        include_hidden: bool = False,
        max_items: int = 80,
    ) -> dict[str, Any]:
        """List files and folders inside a directory (supports 'Downloads', 'Desktop', 'Documents', or any path).

        Args:
            directory: Target folder path or shortcut name ('Downloads', 'Desktop', 'Documents', '~').
            include_hidden: Whether to include dotfiles and hidden items.
            max_items: Maximum entries to return.
        """
        target = resolve_user_path(directory)
        if not target.exists():
            raise FileNotFoundError(f"Directory '{target}' does not exist.")
        if not target.is_dir():
            raise NotADirectoryError(f"'{target}' is a file, not a directory.")

        entries: list[dict[str, Any]] = []
        total_count = 0
        for item in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
            if not include_hidden and item.name.startswith("."):
                continue
            total_count += 1
            if len(entries) >= max_items:
                continue
            try:
                stat = item.stat()
                entries.append(
                    {
                        "name": item.name,
                        "path": str(item),
                        "type": "directory" if item.is_dir() else "file",
                        "size": _human_size(stat.st_size) if item.is_file() else None,
                        "modified": datetime.fromtimestamp(stat.st_mtime).isoformat(
                            timespec="seconds"
                        ),
                    }
                )
            except OSError:
                continue

        return {
            "directory": str(target),
            "returned_count": len(entries),
            "total_count": total_count,
            "items": entries,
        }

    @registry.tool(risk=RiskTier.READ_ONLY, category="filesystem")
    def get_recent_downloads(limit: int = 15, extension_filter: str = "") -> dict[str, Any]:
        """Inspect the most recently modified files in the user's Downloads folder.

        Args:
            limit: Maximum number of recent downloads to return.
            extension_filter: Optional file extension filter such as '.pdf' or '.zip'.
        """
        downloads = resolve_user_path("Downloads")
        if not downloads.exists():
            raise FileNotFoundError(f"Downloads directory '{downloads}' not found.")

        ext = extension_filter.strip().lower()
        if ext and not ext.startswith("."):
            ext = "." + ext

        candidates: list[tuple[float, Path, int]] = []
        for item in downloads.iterdir():
            if ext and item.suffix.lower() != ext:
                continue
            try:
                st = item.stat()
                candidates.append((st.st_mtime, item, st.st_size))
            except OSError:
                continue

        candidates.sort(key=lambda t: t[0], reverse=True)
        selected = [
            {
                "name": path.name,
                "path": str(path),
                "type": "directory" if path.is_dir() else "file",
                "size": _human_size(size) if path.is_file() else None,
                "modified": datetime.fromtimestamp(mtime).isoformat(timespec="seconds"),
            }
            for mtime, path, size in candidates[: max(1, min(limit, 100))]
        ]
        return {
            "downloads_dir": str(downloads),
            "count": len(selected),
            "items": selected,
        }

    @registry.tool(risk=RiskTier.READ_ONLY, category="filesystem")
    def search_files(
        query: str,
        directory: str = "~",
        file_extension: str = "",
        max_results: int = 25,
    ) -> dict[str, Any]:
        """Search recursively for files or folders matching a name substring.

        Args:
            query: Case-insensitive filename substring to search for.
            directory: Root directory or shortcut ('Downloads', 'Documents', 'Desktop', '~').
            file_extension: Optional extension filter like '.pdf', '.docx', '.py'.
            max_results: Maximum number of matching paths to return.
        """
        root = resolve_user_path(directory)
        if not root.exists():
            raise FileNotFoundError(f"Search root '{root}' does not exist.")

        needle = query.strip().lower()
        ext = file_extension.strip().lower()
        if ext and not ext.startswith("."):
            ext = "." + ext

        matches: list[dict[str, Any]] = []
        cap = max(1, min(max_results, 100))

        for current_root, dirnames, filenames in os.walk(root):
            # Prune heavy cache / system subdirectories in-place
            dirnames[:] = [
                d for d in dirnames if d not in _SKIP_SEARCH_DIRS and not d.startswith(".")
            ]

            for dname in dirnames:
                if not ext and needle in dname.lower():
                    full = Path(current_root) / dname
                    matches.append({"name": dname, "path": str(full), "type": "directory"})
                    if len(matches) >= cap:
                        return {"root": str(root), "query": query, "matches": matches}

            for fname in filenames:
                if ext and not fname.lower().endswith(ext):
                    continue
                if needle in fname.lower():
                    full = Path(current_root) / fname
                    try:
                        size = _human_size(full.stat().st_size)
                    except OSError:
                        size = None
                    matches.append(
                        {"name": fname, "path": str(full), "type": "file", "size": size}
                    )
                    if len(matches) >= cap:
                        return {"root": str(root), "query": query, "matches": matches}

        return {"root": str(root), "query": query, "matches": matches}

    @registry.tool(risk=RiskTier.READ_ONLY, category="filesystem")
    def read_document_text(path: str, max_chars: int = 12000) -> dict[str, Any]:
        """Read text content from a plain-text, code, markdown, CSV, JSON, or PDF file.

        Args:
            path: Path to the file to read.
            max_chars: Maximum number of characters to return.
        """
        target = resolve_user_path(path)
        if not target.exists() or not target.is_file():
            raise FileNotFoundError(f"File '{target}' does not exist.")

        cap = max(500, min(max_chars, 50000))
        if target.suffix.lower() == ".pdf":
            reader = PdfReader(str(target))
            chunks: list[str] = []
            current_len = 0
            for idx, page in enumerate(reader.pages, start=1):
                page_text = (page.extract_text() or "").strip()
                if page_text:
                    formatted = f"[Page {idx}]\n{page_text}"
                    chunks.append(formatted)
                    current_len += len(formatted)
                    if current_len >= cap:
                        break
            full_text = "\n\n".join(chunks)
            return {
                "path": str(target),
                "pages": len(reader.pages),
                "truncated": len(full_text) > cap,
                "content": full_text[:cap],
            }

        raw_text = target.read_text(encoding="utf-8", errors="replace")
        return {
            "path": str(target),
            "truncated": len(raw_text) > cap,
            "content": raw_text[:cap],
        }

    @registry.tool(risk=RiskTier.REVERSIBLE, category="filesystem")
    def create_folder(path: str) -> ToolResultWithUndo:
        """Create a new folder (and missing parent directories), recording an undo receipt.

        Args:
            path: Target folder path to create.
        """
        target = resolve_user_path(path)
        if target.exists():
            return ToolResultWithUndo(
                data={"path": str(target), "created": False, "note": "Folder already existed."}
            )

        target.mkdir(parents=True, exist_ok=False)
        return ToolResultWithUndo(
            data={"path": str(target), "created": True},
            undo=UndoRecord(
                action_type="folder_create",
                summary=f"Created folder '{target}'",
                payload={"path": str(target)},
            ),
        )

    @registry.tool(risk=RiskTier.REVERSIBLE, category="filesystem")
    def write_text_file(
        path: str,
        content: str,
        overwrite: bool = False,
    ) -> ToolResultWithUndo:
        """Create or update a plain-text, markdown, JSON, or note file with deterministic undo.

        Args:
            path: Target file path (supports 'Desktop/notes.md', 'Documents/todo.txt', or full path).
            content: Text content to write into the file.
            overwrite: Set True to overwrite an existing file (previous contents are saved for undo).
        """
        target = resolve_user_path(path)
        existed = target.exists()
        if existed and not overwrite:
            raise FileExistsError(
                f"File '{target}' already exists. Pass overwrite=True to replace it."
            )
        previous_content = target.read_text(encoding="utf-8", errors="replace") if existed else ""
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return ToolResultWithUndo(
            data={
                "path": str(target),
                "bytes_written": len(content.encode("utf-8")),
                "overwritten": existed,
                "verification_status": "passed" if target.is_file() else "failed",
            },
            undo=UndoRecord(
                action_type="file_write",
                summary=f"{'Updated' if existed else 'Created'} file '{target.name}'",
                payload={
                    "path": str(target),
                    "existed": existed,
                    "previous_content": previous_content[:50000],
                },
            ),
        )

    @registry.tool(risk=RiskTier.REVERSIBLE, category="filesystem")
    def move_or_rename_files(moves: list[dict[str, str]]) -> ToolResultWithUndo:
        """Move or rename one or more files/folders safely without overwriting existing files.

        Args:
            moves: List of move objects, each having 'source' and 'destination' file paths.
        """
        if not moves:
            raise ValueError("Provide at least one {'source': ..., 'destination': ...} entry.")

        validated_pairs: list[tuple[Path, Path]] = []
        seen_destinations: set[Path] = set()
        for entry in moves:
            if "source" not in entry or "destination" not in entry:
                raise ValueError("Each move item must specify 'source' and 'destination'.")
            src = resolve_user_path(entry["source"])
            dst = resolve_user_path(entry["destination"])
            if not src.exists():
                raise FileNotFoundError(f"Source path '{src}' does not exist.")
            # If destination is an existing folder, move inside that folder preserving filename
            if dst.exists() and dst.is_dir():
                dst = dst / src.name
            if dst.exists():
                raise FileExistsError(
                    f"Destination '{dst}' already exists. Refusing to overwrite."
                )
            resolved_dst = dst.resolve()
            if resolved_dst in seen_destinations:
                raise FileExistsError(
                    f"Duplicate destination '{dst}' within the same batch. Refusing to overwrite."
                )
            seen_destinations.add(resolved_dst)
            validated_pairs.append((src, dst))

        completed: list[dict[str, str]] = []
        try:
            for src, dst in validated_pairs:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(dst))
                completed.append({"from": str(src), "to": str(dst)})
        except Exception as exc:
            # Atomic partial-failure recovery: roll back every move completed before the error
            rolled_back = 0
            for item in reversed(completed):
                try:
                    shutil.move(item["to"], item["from"])
                    rolled_back += 1
                except OSError:
                    pass
            raise OSError(
                f"Partial move failure ({exc}); automatically rolled back {rolled_back} completed move(s)."
            ) from exc

        return ToolResultWithUndo(
            data={"moved_count": len(completed), "moves": completed},
            undo=UndoRecord(
                action_type="file_move",
                summary=f"Moved/renamed {len(completed)} item(s)",
                payload={"moves": completed},
            ),
        )
