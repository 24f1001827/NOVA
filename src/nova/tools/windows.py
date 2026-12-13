"""Native Windows desktop window inspection, focusing, snapping, and closing tools."""

from __future__ import annotations

import ctypes
import sys
from typing import Any

import psutil

from nova.core.registry import ToolRegistry
from nova.core.types import RiskTier

if sys.platform == "win32":
    import win32api
    import win32con
    import win32gui
    import win32process


def _require_windows() -> None:
    if sys.platform != "win32":
        raise RuntimeError("Window automation tools require Windows.")


def _process_info_for_hwnd(hwnd: int) -> tuple[int, str, str | None]:
    _, pid = win32process.GetWindowThreadProcessId(hwnd)
    try:
        proc = psutil.Process(pid)
        return pid, proc.name(), proc.exe()
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return pid, "unknown", None


def _enumerate_user_windows(filter_text: str = "") -> list[dict[str, Any]]:
    _require_windows()
    needle = filter_text.strip().lower()
    results: list[dict[str, Any]] = []
    shell_hwnd = int(ctypes.windll.user32.GetShellWindow())

    def _callback(hwnd: int, _: Any) -> bool:
        try:
            if hwnd == shell_hwnd or not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd):
                return True
            title = (win32gui.GetWindowText(hwnd) or "").strip()
            if not title or title in {"Program Manager", "Windows Input Experience"}:
                return True
            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
            if right - left <= 0 and bottom - top <= 0 and not win32gui.IsIconic(hwnd):
                return True
        except win32gui.error:
            return True

        pid, proc_name, _ = _process_info_for_hwnd(hwnd)
        if needle and needle not in title.lower() and needle not in proc_name.lower():
            return True

        results.append(
            {
                "hwnd": hwnd,
                "title": title,
                "process_name": proc_name,
                "pid": pid,
                "is_minimized": bool(win32gui.IsIconic(hwnd)),
                "bounds": {"left": left, "top": top, "right": right, "bottom": bottom},
            }
        )
        return True

    win32gui.EnumWindows(_callback, None)
    return results


def _find_best_window(title_query: str) -> dict[str, Any]:
    matches = _enumerate_user_windows(title_query)
    if not matches:
        all_titles = [w["title"] for w in _enumerate_user_windows()[:15]]
        raise LookupError(
            f"No open window matching '{title_query}' is currently open. "
            f"Open windows: {all_titles}. If the app is closed, launch it first with launch_application."
        )
    q = title_query.strip().lower()
    # Prefer exact or prefix matches on title/process before general substring matches
    matches.sort(
        key=lambda w: (
            0 if w["title"].lower() == q else (1 if w["title"].lower().startswith(q) else 2),
            len(w["title"]),
        )
    )
    return matches[0]


def register_window_tools(registry: ToolRegistry) -> None:
    """Register Windows desktop window perception and arrangement tools."""

    @registry.tool(risk=RiskTier.READ_ONLY, category="windows")
    def get_active_window() -> dict[str, Any]:
        """Get metadata about the currently active foreground window on the desktop."""
        _require_windows()
        hwnd = win32gui.GetForegroundWindow()
        if not hwnd or not win32gui.IsWindow(hwnd):
            return {"active": False}
        try:
            title = win32gui.GetWindowText(hwnd)
            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        except win32gui.error:
            return {"active": False}
        pid, proc_name, exe_path = _process_info_for_hwnd(hwnd)
        return {
            "active": True,
            "hwnd": hwnd,
            "title": title,
            "process_name": proc_name,
            "pid": pid,
            "exe_path": exe_path,
            "bounds": {"left": left, "top": top, "right": right, "bottom": bottom},
        }

    @registry.tool(risk=RiskTier.READ_ONLY, category="windows")
    def list_open_windows(filter_text: str = "") -> dict[str, Any]:
        """List all visible open desktop windows, optionally filtered by title or process name.

        Args:
            filter_text: Optional case-insensitive filter matching window title or process name.
        """
        windows = _enumerate_user_windows(filter_text)
        return {"count": len(windows), "windows": windows}

    @registry.tool(risk=RiskTier.READ_ONLY, category="windows")
    def focus_window(title_query: str) -> dict[str, Any]:
        """Restore (if minimized) and bring a matching open window to the foreground.

        Args:
            title_query: Substring of the target window title or process name (e.g., 'Chrome', 'Notepad').
        """
        target = _find_best_window(title_query)
        hwnd = target["hwnd"]
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        try:
            win32gui.SetForegroundWindow(hwnd)
        except win32gui.error:
            # Windows foreground lock fallback: tap virtual Menu key to permit foreground switch
            win32api.keybd_event(win32con.VK_MENU, 0, 0, 0)
            win32api.keybd_event(win32con.VK_MENU, 0, win32con.KEYEVENTF_KEYUP, 0)
            win32gui.SetForegroundWindow(hwnd)
        return {"focused": True, "window": target}

    @registry.tool(risk=RiskTier.REVERSIBLE, category="windows")
    def snap_window(title_query: str, position: str) -> dict[str, Any]:
        """Arrange or snap an open window ('left', 'right', 'maximize', 'minimize', 'restore').

        Args:
            title_query: Window title or process name substring.
            position: Target layout — one of 'left', 'right', 'maximize', 'minimize', or 'restore'.
        """
        target = _find_best_window(title_query)
        hwnd = target["hwnd"]
        pos = position.strip().lower()

        if pos == "maximize":
            win32gui.ShowWindow(hwnd, win32con.SW_MAXIMIZE)
        elif pos == "minimize":
            win32gui.ShowWindow(hwnd, win32con.SW_MINIMIZE)
        elif pos == "restore":
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        elif pos in {"left", "right"}:
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            monitor = win32api.MonitorFromWindow(hwnd, win32con.MONITOR_DEFAULTTONEAREST)
            work_left, work_top, work_right, work_bottom = win32api.GetMonitorInfo(monitor)["Work"]
            half_width = (work_right - work_left) // 2
            height = work_bottom - work_top
            x = work_left if pos == "left" else work_left + half_width
            win32gui.MoveWindow(hwnd, x, work_top, half_width, height, True)
        else:
            raise ValueError(
                "Invalid position. Choose 'left', 'right', 'maximize', 'minimize', or 'restore'."
            )

        return {"snapped": True, "position": pos, "window": target["title"]}

    @registry.tool(risk=RiskTier.CONFIRM_REQUIRED, category="windows")
    def close_window(title_query: str) -> dict[str, Any]:
        """Politely request an open desktop window to close (WM_CLOSE).

        Args:
            title_query: Window title or process name substring to close.
        """
        target = _find_best_window(title_query)
        win32gui.PostMessage(target["hwnd"], win32con.WM_CLOSE, 0, 0)
        return {"close_requested": True, "window": target["title"], "pid": target["pid"]}
