"""Privacy-tiered unified desktop context perception tool (basic | extended | visual)."""

from __future__ import annotations

from typing import Any

from nova.config import NovaSettings
from nova.core.registry import ToolRegistry
from nova.core.types import RiskTier


def register_desktop_context_tools(
    registry: ToolRegistry,
    *,
    settings: NovaSettings,
) -> None:
    """Register unified `get_desktop_context` with strict basic/extended/visual privacy tiers."""

    @registry.tool(risk=RiskTier.READ_ONLY, category="vision")
    def get_desktop_context(
        level: str = "basic",
        visual_question: str = "",
    ) -> dict[str, Any]:
        """Get a structured, privacy-tiered snapshot of what the user is currently looking at.

        Request the MINIMUM level needed:
        - 'basic': Active application & window title only (fastest, ~5ms, highest privacy).
        - 'extended': Active window + list of open windows + top interactive UI controls (no screenshot).
        - 'visual': Everything in 'extended' PLUS a screenshot & multimodal visual analysis.

        Args:
            level: Privacy/detail tier: 'basic', 'extended', or 'visual'.
            visual_question: Optional specific question when level='visual' (e.g. 'What error is shown?').
        """
        tier = (level or "basic").strip().lower()
        if tier not in {"basic", "extended", "visual"}:
            raise ValueError("level must be one of: 'basic', 'extended', 'visual'.")

        snapshot: dict[str, Any] = {
            "privacy_level": tier,
            "screenshot_captured": False,
        }

        # Level 1 (Basic): Active window only
        active_tool = registry.get("get_active_window")
        if active_tool is not None:
            try:
                snapshot["active_window"] = active_tool.fn()
            except Exception as exc:  # noqa: BLE001
                snapshot["active_window"] = {"error": str(exc)}

        if tier == "basic":
            return snapshot

        # Level 2 (Extended): Open windows + active UI controls (strictly NO screenshot)
        list_win_tool = registry.get("list_open_windows")
        if list_win_tool is not None:
            try:
                wins = list_win_tool.fn(filter_text="")
                snapshot["open_windows"] = wins.get("windows", [])[:15]
            except Exception as exc:  # noqa: BLE001
                snapshot["open_windows"] = [{"error": str(exc)}]

        active_title = ""
        if isinstance(snapshot.get("active_window"), dict):
            active_title = str(snapshot["active_window"].get("title", "") or "")

        inspect_ui_tool = registry.get("inspect_window_controls")
        if inspect_ui_tool is not None and active_title:
            try:
                ui = inspect_ui_tool.fn(window_title=active_title, max_controls=25)
                snapshot["active_ui_controls"] = ui.get("controls", [])[:20]
            except Exception:  # noqa: BLE001
                snapshot["active_ui_controls"] = []

        if tier == "extended":
            return snapshot

        # Level 3 (Visual): Capture screenshot + multimodal analysis
        analyze_tool = registry.get("analyze_screen")
        if analyze_tool is not None:
            q = (
                visual_question.strip()
                or "Summarize the active window and highlight any visible errors or key content."
            )
            snapshot["visual_analysis"] = analyze_tool.fn(question=q, window_title="")
            snapshot["screenshot_captured"] = True
        else:
            snapshot["visual_analysis"] = {
                "note": f"Vision tool unavailable (model={settings.gemini_model})."
            }

        return snapshot
