"""System telemetry, clipboard, verified application launcher, and gated shell execution tools."""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import psutil
import pyperclip

from nova.core.registry import ToolRegistry
from nova.core.types import RiskTier, ToolResultWithUndo, UndoRecord
from nova.tools.filesystem import resolve_user_path
from nova.tools.windows import _enumerate_user_windows

_APP_ALIASES = {
    "notepad": "notepad.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "paint": "mspaint.exe",
    "snipping tool": "SnippingTool.exe",
    "explorer": "explorer.exe",
    "file explorer": "explorer.exe",
    "task manager": "taskmgr.exe",
    "cmd": "cmd.exe",
    "powershell": "powershell.exe",
    "terminal": "wt.exe",
    "windows terminal": "wt.exe",
    "edge": "msedge",
    "microsoft edge": "msedge",
    "chrome": "chrome",
    "google chrome": "chrome",
    "vscode": "code",
    "vs code": "code",
    "settings": "ms-settings:",
    "clock": "ms-clock:",
    "stopwatch": "ms-clock:",
    "timer": "ms-clock:",
    "alarm": "ms-clock:",
    "photos": "ms-photos:",
    "camera": "microsoft.windows.camera:",
    "store": "ms-windows-store:",
    "microsoft store": "ms-windows-store:",
    "spotify": "spotify:",
    "discord": "discord:",
    "whatsapp": "whatsapp:",
}

_INSTALLER_KEYWORDS = ("setup", "install", "installer", "uninstall", "unins000")
_STORE_INDICATORS = ("microsoft store", "winstore.app", "openwith", "pick an app")


def _find_start_menu_shortcut(app_query: str) -> Path | None:
    """Search Windows Start Menu folders for an installed app shortcut (.lnk), skipping installers."""
    if sys.platform != "win32":
        return None

    needle = app_query.strip().lower()
    want_installer = any(k in needle for k in _INSTALLER_KEYWORDS)

    roots = [
        Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        Path(os.environ.get("PROGRAMDATA", "C:\\ProgramData"))
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs",
    ]

    candidates: list[Path] = []
    for root in roots:
        if not root.exists():
            continue
        for lnk in root.rglob("*.lnk"):
            stem = lnk.stem.lower()
            if not want_installer and any(k in stem for k in _INSTALLER_KEYWORDS):
                continue
            if needle == stem:
                return lnk
            if needle in stem:
                candidates.append(lnk)

    candidates.sort(key=lambda p: len(p.stem))
    return candidates[0] if candidates else None


def _classify_post_launch_windows(
    requested_app: str,
    before_hwnds: set[int],
) -> dict[str, Any]:
    """Observe newly opened windows after launch to verify whether the real app, Store, or Setup opened."""
    if sys.platform != "win32":
        return {"verification_status": "unverified_non_windows", "new_windows": []}

    new_windows: list[dict[str, Any]] = []
    # Poll up to ~1.5s for the spawned application's main window to appear
    for _ in range(5):
        time.sleep(0.3)
        current = _enumerate_user_windows()
        new_windows = [w for w in current if w["hwnd"] not in before_hwnds]
        if new_windows:
            break

    compact_new = [
        {"title": w["title"], "process_name": w["process_name"]}
        for w in new_windows[:6]
    ]
    req_lower = requested_app.strip().lower()
    want_installer = any(k in req_lower for k in _INSTALLER_KEYWORDS)

    for w in compact_new:
        combined = f"{w['title']} {w['process_name']}".lower()
        if any(st in combined for st in _STORE_INDICATORS) and "store" not in req_lower:
            return {
                "verification_status": "redirected_to_microsoft_store",
                "new_windows": compact_new,
                "warning": (
                    f"'{requested_app}' does not appear to be installed; Windows opened "
                    f"'{w['title']}' ({w['process_name']}) instead."
                ),
            }
        if not want_installer and any(inst in combined for inst in _INSTALLER_KEYWORDS):
            return {
                "verification_status": "opened_installer_instead_of_app",
                "new_windows": compact_new,
                "warning": (
                    f"Opened an installer/setup window ('{w['title']}') rather than an "
                    f"installed '{requested_app}' app."
                ),
            }

    if compact_new:
        return {
            "verification_status": "verified_window_opened",
            "new_windows": compact_new,
        }

    # Check if an already-open instance exists even though no new HWND appeared
    existing = [
        {"title": w["title"], "process_name": w["process_name"]}
        for w in _enumerate_user_windows(req_lower)[:3]
    ]
    if existing:
        return {
            "verification_status": "already_open_window_detected",
            "existing_windows": existing,
        }

    return {
        "verification_status": "process_started_no_window_yet",
        "new_windows": [],
    }


def register_system_tools(registry: ToolRegistry) -> None:
    """Register OS telemetry, clipboard, verified launcher, and terminal tools."""

    @registry.tool(risk=RiskTier.READ_ONLY, category="system")
    def get_system_status() -> dict[str, Any]:
        """Get real-time Windows system health: CPU, memory, disk space, battery, and top processes."""
        vm = psutil.virtual_memory()
        disk = psutil.disk_usage(Path.home().anchor or "C:\\")
        battery = psutil.sensors_battery()

        procs: list[dict[str, Any]] = []
        for proc in psutil.process_iter(["pid", "name", "memory_info"]):
            try:
                mem_mb = (proc.info["memory_info"].rss or 0) / (1024 * 1024)
                procs.append(
                    {
                        "pid": proc.info["pid"],
                        "name": proc.info["name"],
                        "memory_mb": round(mem_mb, 1),
                    }
                )
            except (psutil.NoSuchProcess, psutil.AccessDenied, AttributeError):
                continue
        procs.sort(key=lambda p: p["memory_mb"], reverse=True)

        return {
            "os": f"{platform.system()} {platform.release()} ({platform.version()})",
            "cpu_percent": psutil.cpu_percent(interval=0.15),
            "cpu_logical_cores": psutil.cpu_count(logical=True),
            "ram_used_gb": round((vm.total - vm.available) / (1024**3), 2),
            "ram_total_gb": round(vm.total / (1024**3), 2),
            "ram_percent": vm.percent,
            "disk_free_gb": round(disk.free / (1024**3), 2),
            "disk_total_gb": round(disk.total / (1024**3), 2),
            "battery": (
                {
                    "percent": round(battery.percent, 1),
                    "power_plugged": battery.power_plugged,
                }
                if battery
                else None
            ),
            "top_memory_processes": procs[:8],
        }

    @registry.tool(risk=RiskTier.READ_ONLY, category="system")
    def read_clipboard(max_chars: int = 8000) -> dict[str, Any]:
        """Read the current text contents of the system clipboard.

        Args:
            max_chars: Maximum characters to return from the clipboard.
        """
        text = pyperclip.paste() or ""
        cap = max(200, min(max_chars, 30000))
        return {
            "length": len(text),
            "truncated": len(text) > cap,
            "text": text[:cap],
        }

    @registry.tool(risk=RiskTier.REVERSIBLE, category="system")
    def write_clipboard(text: str) -> ToolResultWithUndo:
        """Copy text to the system clipboard, saving prior clipboard contents for undo.

        Args:
            text: Text string to copy into the clipboard.
        """
        previous = pyperclip.paste() or ""
        pyperclip.copy(text)
        return ToolResultWithUndo(
            data={"copied_chars": len(text)},
            undo=UndoRecord(
                action_type="clipboard_write",
                summary=f"Wrote {len(text)} chars to clipboard",
                payload={"previous_text": previous},
            ),
        )

    @registry.tool(risk=RiskTier.REVERSIBLE, category="system")
    def launch_application(target: str) -> dict[str, Any]:
        """Launch a Windows app, Start Menu program, URI, URL, or folder—and verify what window opened.

        Args:
            target: Friendly app name ('notepad', 'calculator', 'chrome', 'spotify', 'vscode'), URL, or path.
        """
        cleaned = target.strip()
        before_hwnds = (
            {w["hwnd"] for w in _enumerate_user_windows()}
            if sys.platform == "win32"
            else set()
        )

        # 1. Check installed Start Menu shortcuts first (avoids running stray Setup.exe files!)
        if not cleaned.startswith(("http://", "https://", "ms-")) and not Path(cleaned).exists():
            shortcut = _find_start_menu_shortcut(cleaned)
            if shortcut is not None and hasattr(os, "startfile"):
                os.startfile(str(shortcut))
                obs = _classify_post_launch_windows(cleaned, before_hwnds)
                return {
                    "requested": cleaned,
                    "resolved_target": str(shortcut),
                    "method": "start_menu_shortcut",
                    **obs,
                }

        resolved_target = _APP_ALIASES.get(cleaned.lower(), cleaned)

        # 2. Direct executable on PATH
        which_hit = shutil.which(resolved_target)
        if which_hit:
            subprocess.Popen([which_hit], close_fds=True)
            obs = _classify_post_launch_windows(cleaned, before_hwnds)
            return {
                "requested": cleaned,
                "resolved_target": which_hit,
                "method": "PATH_executable",
                **obs,
            }

        # 3. Windows protocol URI / registered App Paths / Folders via os.startfile
        if hasattr(os, "startfile"):
            os.startfile(resolved_target)
            obs = _classify_post_launch_windows(cleaned, before_hwnds)
            return {
                "requested": cleaned,
                "resolved_target": resolved_target,
                "method": "os_startfile",
                **obs,
            }

        raise RuntimeError(f"Could not locate or launch '{target}'.")

    @registry.tool(risk=RiskTier.CONFIRM_REQUIRED, category="system")
    def run_shell_command(command: str, working_directory: str = ".") -> dict[str, Any]:
        """Execute an explicitly user-approved PowerShell expression directly (do NOT wrap in 'powershell -Command').

        Args:
            command: Raw PowerShell expression to execute (e.g. 'Get-Process | Select -First 5'). Avoid nested 'powershell -Command' wrappers.
            working_directory: Directory in which to run the command.
        """
        cwd = resolve_user_path(working_directory)
        if not cwd.exists() or not cwd.is_dir():
            raise NotADirectoryError(f"Working directory '{cwd}' does not exist.")

        completed = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=25,
            check=False,
        )
        return {
            "exit_code": completed.returncode,
            "working_directory": str(cwd),
            "stdout": (completed.stdout or "").strip()[:8000],
            "stderr": (completed.stderr or "").strip()[:4000],
        }
