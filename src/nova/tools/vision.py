"""Screen capture and multimodal visual understanding ('NOVA's Eyes')."""

from __future__ import annotations

import base64
import io
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from PIL import Image, ImageGrab

from nova.config import NovaSettings
from nova.core.registry import ToolRegistry
from nova.core.types import RiskTier
from nova.tools.desktop_ui import collect_window_uia_controls
from nova.tools.windows import _find_best_window

if sys.platform == "win32":
    import win32gui


def _prune_old_screenshots(directory: Path, keep_latest: int = 12) -> None:
    files = sorted(
        directory.glob("screen_*.jpg"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for stale in files[keep_latest:]:
        stale.unlink(missing_ok=True)


def capture_screen_image(
    *,
    screenshots_dir: Path,
    target_window: str = "",
    max_width: int = 1536,
) -> tuple[Path, bytes, dict[str, Any]]:
    """Capture the full primary screen or a specific window as an optimized JPEG."""
    screenshots_dir.mkdir(parents=True, exist_ok=True)
    bbox: tuple[int, int, int, int] | None = None
    target_label = "primary_screen"
    matched_hwnd: int | None = None

    if target_window.strip() and sys.platform == "win32":
        win = _find_best_window(target_window)
        matched_hwnd = int(win["hwnd"])
        target_label = str(win["title"])
        if not win32gui.IsIconic(matched_hwnd):
            left, top, right, bottom = win32gui.GetWindowRect(matched_hwnd)
            if right > left and bottom > top:
                bbox = (left, top, right, bottom)

    img = ImageGrab.grab(bbox=bbox)
    orig_w, orig_h = img.size
    if orig_w > max_width:
        ratio = max_width / float(orig_w)
        img = img.resize((max_width, max(1, round(orig_h * ratio))), Image.Resampling.LANCZOS)

    rgb = img.convert("RGB")
    buf = io.BytesIO()
    rgb.save(buf, format="JPEG", quality=82, optimize=True)
    jpeg_bytes = buf.getvalue()

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = screenshots_dir / f"screen_{stamp}.jpg"
    out_path.write_bytes(jpeg_bytes)
    _prune_old_screenshots(screenshots_dir)

    meta = {
        "target": target_label,
        "hwnd": matched_hwnd,
        "path": str(out_path),
        "width": rgb.width,
        "height": rgb.height,
        "size_kb": round(len(jpeg_bytes) / 1024.0, 1),
    }
    return out_path, jpeg_bytes, meta


def register_vision_tools(registry: ToolRegistry, *, settings: NovaSettings) -> None:
    """Register screenshot capture and multimodal visual screen understanding tools."""
    screenshots_dir = settings.resolved_data_dir / "screenshots"

    @registry.tool(risk=RiskTier.READ_ONLY, category="vision")
    def capture_screenshot(target_window: str = "") -> dict[str, Any]:
        """Capture a screenshot of the entire desktop or a specific open application window.

        Args:
            target_window: Optional window title or process substring (empty captures full screen).
        """
        _, _, meta = capture_screen_image(
            screenshots_dir=screenshots_dir,
            target_window=target_window,
        )
        return meta

    @registry.tool(risk=RiskTier.READ_ONLY, category="vision")
    def analyze_screen(question: str, target_window: str = "") -> dict[str, Any]:
        """Look at the user's screen (or a specific window) and answer a visual question about what's displayed.

        Args:
            question: What to inspect, read, or summarize visually from the screen.
            target_window: Optional window title substring to focus visual capture on one app.
        """
        _, jpeg_bytes, meta = capture_screen_image(
            screenshots_dir=screenshots_dir,
            target_window=target_window,
        )

        # Primary visual brain: Gemini 4 Multimodal Vision via Interactions API
        if settings.has_gemini_key:
            try:
                from google import genai

                client = genai.Client(
                    api_key=settings.gemini_api_key,
                    http_options={
                        "timeout": 22000,
                        "retry_options": {"attempts": 1},
                    },
                )
                interaction = client.interactions.create(
                    model=settings.gemini_model,
                    store=False,
                    input=[
                        {
                            "type": "text",
                            "text": (
                                "You are NOVA's visual perception subsystem inspecting the user's Windows screen. "
                                f"Answer concisely and accurately: {question}"
                            ),
                        },
                        {
                            "type": "image",
                            "data": base64.b64encode(jpeg_bytes).decode("utf-8"),
                            "mime_type": "image/jpeg",
                        },
                    ],
                )
                return {
                    **meta,
                    "vision_provider": f"gemini/{settings.gemini_model}",
                    "analysis": (getattr(interaction, "output_text", "") or "").strip(),
                }
            except Exception as exc:  # noqa: BLE001
                vision_err = str(exc)
            else:
                vision_err = ""
        else:
            vision_err = "GEMINI_API_KEY not configured."

        # Resilient fallback: extract Windows UI Automation Accessibility Tree of the window!
        uia_controls: list[dict[str, Any]] = []
        if sys.platform == "win32":
            hwnd = meta.get("hwnd") or int(win32gui.GetForegroundWindow() or 0)
            if hwnd and win32gui.IsWindow(hwnd):
                uia_controls = collect_window_uia_controls(hwnd, max_controls=35)

        return {
            **meta,
            "vision_provider": "uia_accessibility_fallback",
            "note": (
                f"Cloud multimodal vision unavailable ({vision_err[:100]}). "
                "Saved screenshot to disk and extracted live UI Automation controls instead."
            ),
            "visible_ui_controls": uia_controls,
        }
