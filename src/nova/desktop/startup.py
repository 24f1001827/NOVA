"""Windows Startup (Login Auto-Launch in Silent System Tray) helper for NOVA."""

from __future__ import annotations

import sys
from pathlib import Path

from nova.desktop.icon import generate_nova_ico


def _startup_shortcut_path() -> Path | None:
    if sys.platform != "win32":
        return None
    import win32com.client

    shell = win32com.client.Dispatch("WScript.Shell")
    startup_dir = Path(str(shell.SpecialFolders("Startup")))
    return startup_dir / "NOVA.lnk"


def is_windows_startup_enabled() -> bool:
    """Return True if NOVA is configured to start silently in the tray on Windows login."""
    try:
        lnk = _startup_shortcut_path()
        return bool(lnk and lnk.exists())
    except Exception:  # noqa: BLE001
        return False


def set_windows_startup_enabled(enabled: bool, project_root: Path | None = None) -> tuple[bool, str]:
    """Enable or disable NOVA auto-launching silently in the Windows System Tray at login."""
    if sys.platform != "win32":
        return False, "Windows Startup integration is only available on Windows."

    import win32com.client

    lnk_path = _startup_shortcut_path()
    if lnk_path is None:
        return False, "Could not locate Windows Startup folder."

    if not enabled:
        lnk_path.unlink(missing_ok=True)
        return True, "Removed NOVA from Windows Startup."

    root = (project_root or Path(__file__).resolve().parents[3]).resolve()
    pythonw = root / ".venv" / "Scripts" / "pythonw.exe"
    if not pythonw.exists():
        return False, f"pythonw.exe not found at {pythonw}"

    ico_path = generate_nova_ico(root / "assets" / "nova.ico")
    shell = win32com.client.Dispatch("WScript.Shell")
    shortcut = shell.CreateShortCut(str(lnk_path))
    shortcut.TargetPath = str(pythonw)
    shortcut.Arguments = "-m nova.desktop.launcher --tray"
    shortcut.WorkingDirectory = str(root)
    shortcut.IconLocation = f"{ico_path},0"
    shortcut.Description = "NOVA — Always-On Background Voice Assistant (Tray)"
    shortcut.WindowStyle = 1
    shortcut.save()
    return True, f"Enabled silent tray startup at {lnk_path}"
