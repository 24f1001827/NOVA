"""Live Windows smoke tests verifying Win32 window enumeration and foreground inspection."""

from __future__ import annotations

import sys

import pytest

from nova.core.registry import ToolRegistry
from nova.tools.windows import register_window_tools


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only Win32 API tests")
def test_windows_list_and_active_window_execute_cleanly() -> None:
    registry = ToolRegistry()
    register_window_tools(registry)

    list_spec = registry.get("list_open_windows")
    active_spec = registry.get("get_active_window")
    snap_spec = registry.get("snap_window")
    assert list_spec is not None
    assert active_spec is not None
    assert snap_spec is not None

    open_res = list_spec.fn(filter_text="")
    assert "count" in open_res
    assert isinstance(open_res["windows"], list)

    active_res = active_spec.fn()
    assert "active" in active_res

    # Non-existent window raises clean LookupError listing currently open windows
    with pytest.raises(LookupError, match="Open windows:"):
        snap_spec.fn(title_query="__nonexistent_nova_test_window_xyz__", position="right")
