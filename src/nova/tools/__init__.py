"""Factory assembling NOVA's complete OS, window, UIA, browser, vision, filesystem, and memory suite."""

from __future__ import annotations

from nova.config import NovaSettings, load_settings
from nova.core.registry import ToolRegistry
from nova.memory.preferences import StructuredMemoryStore
from nova.memory.semantic import HybridMemoryEngine
from nova.security.undo import UndoManager
from nova.tools.browser import register_browser_tools
from nova.tools.desktop_context import register_desktop_context_tools
from nova.tools.desktop_ui import register_desktop_ui_tools
from nova.tools.filesystem import register_filesystem_tools
from nova.tools.memory_tools import register_memory_and_undo_tools
from nova.tools.system import register_system_tools
from nova.tools.utilities import register_utility_tools
from nova.tools.vision import register_vision_tools
from nova.tools.windows import register_window_tools


def build_default_registry(
    *,
    memory: StructuredMemoryStore,
    undo: UndoManager,
    hybrid_memory: HybridMemoryEngine | None = None,
    settings: NovaSettings | None = None,
) -> ToolRegistry:
    """Create a fresh ToolRegistry populated with all 36 built-in NOVA tools."""
    cfg = settings or load_settings()
    registry = ToolRegistry()
    register_filesystem_tools(registry)
    register_window_tools(registry)
    register_desktop_ui_tools(registry)
    register_system_tools(registry)
    register_utility_tools(registry)
    register_browser_tools(
        registry,
        profile_dir=cfg.resolved_data_dir / "browser_profile",
    )
    register_vision_tools(registry, settings=cfg)
    register_desktop_context_tools(registry, settings=cfg)
    register_memory_and_undo_tools(
        registry,
        memory=memory,
        hybrid_memory=hybrid_memory,
        undo=undo,
    )
    return registry
