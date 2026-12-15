"""Tests for Phase 3 tools: post-launch window verification, vision capture, UIA, and 33-tool registry."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from nova.config import NovaSettings
from nova.core.engine import NovaEngine
from nova.tools.desktop_ui import match_control
from nova.tools.system import _classify_post_launch_windows
from nova.tools.vision import capture_screen_image


def test_default_registry_loads_all_33_phase3_tools(tmp_path: Path) -> None:
    settings = NovaSettings(_env_file=None, data_dir=tmp_path / ".nova_data")
    engine = NovaEngine(settings)

    tool_names = {spec.name for spec in engine.registry.list_tools()}
    assert len(tool_names) == 44
    assert "get_desktop_context" in tool_names
    assert {"write_text_file", "set_timer", "control_stopwatch", "set_screen_brightness"}.issubset(
        tool_names
    )

    # Verify Phase 3 & 4 browser, UIA, vision, and semantic memory tools are present
    expected_new = {
        "browser_open_url",
        "browser_search_web",
        "browser_read_page",
        "browser_click",
        "browser_type_text",
        "browser_list_or_switch_tabs",
        "inspect_window_controls",
        "click_window_control",
        "control_media_and_volume",
        "send_keyboard_input",
        "capture_screenshot",
        "analyze_screen",
        "save_memory_fact",
        "search_memory",
        "forget_memory",
    }
    assert expected_new.issubset(tool_names)
    assert len(engine.registry.gemini_tools()) == 44
    assert len(engine.registry.groq_tools()) == 44


@pytest.mark.skipif(sys.platform != "win32", reason="Windows post-launch classification test")
def test_post_launch_verification_flags_store_and_installer_redirects() -> None:
    # 1. Microsoft Store redirect (e.g. 'spotify:' when Spotify isn't installed)
    fake_store_windows = [
        {"hwnd": 101, "title": "VS Code", "process_name": "Code.exe"},
        {"hwnd": 202, "title": "Spotify - Microsoft Store", "process_name": "WinStore.App.exe"},
    ]
    with (
        patch("nova.tools.system._enumerate_user_windows", return_value=fake_store_windows),
        patch("nova.tools.system.time.sleep"),
    ):
        res_store = _classify_post_launch_windows("spotify", before_hwnds={101})
    assert res_store["verification_status"] == "redirected_to_microsoft_store"
    assert "does not appear to be installed" in res_store["warning"]

    # 2. Setup/Installer opened instead of installed app (e.g. SpotifySetup.exe)
    fake_setup_windows = [
        {"hwnd": 101, "title": "VS Code", "process_name": "Code.exe"},
        {"hwnd": 303, "title": "Spotify Installer", "process_name": "SpotifySetup.exe"},
    ]
    with (
        patch("nova.tools.system._enumerate_user_windows", return_value=fake_setup_windows),
        patch("nova.tools.system.time.sleep"),
    ):
        res_setup = _classify_post_launch_windows("spotify", before_hwnds={101})
    assert res_setup["verification_status"] == "opened_installer_instead_of_app"
    assert "installer/setup" in res_setup["warning"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows desktop screenshot test")
def test_capture_screen_image_saves_valid_jpeg(tmp_path: Path) -> None:
    shots_dir = tmp_path / "screenshots"
    out_path, jpeg_bytes, meta = capture_screen_image(screenshots_dir=shots_dir)

    assert out_path.exists()
    assert jpeg_bytes[:2] == b"\xff\xd8"  # Valid JPEG SOI header
    assert meta["width"] > 0
    assert meta["height"] > 0
    assert meta["size_kb"] > 0


def test_match_control_ranking_prefers_exact_then_prefix_then_shortest() -> None:
    entries = [
        {"type": "Button", "name": "Seven", "automation_id": "num7Button", "element": None},
        {"type": "Button", "name": "Seventy", "automation_id": "num70Button", "element": None},
        {"type": "Button", "name": "Plus", "automation_id": "plusButton", "element": None},
        {"type": "Button", "name": "Plus Minus", "automation_id": "negateButton", "element": None},
    ]
    assert match_control(entries, "seven")["name"] == "Seven"  # type: ignore[index]
    assert match_control(entries, "plus")["name"] == "Plus"  # type: ignore[index]
    assert match_control(entries, "num7Button")["name"] == "Seven"  # type: ignore[index]
    assert match_control(entries, "does_not_exist") is None


def test_dynamic_tool_category_routing_reduces_token_footprint(tmp_path: Path) -> None:
    settings = NovaSettings(_env_file=None, data_dir=tmp_path / ".nova_data")
    engine = NovaEngine(settings)

    cats = engine.registry.select_categories_for_query(
        "Search the web for uv python package manager and summarize"
    )
    assert cats is not None
    assert "browser" in cats
    routed_tools = engine.registry.groq_tools(categories=cats)
    # Routed subset is dramatically smaller than shipping all 33 tool schemas
    assert len(routed_tools) <= 10
    assert len(routed_tools) < len(engine.registry.groq_tools())
