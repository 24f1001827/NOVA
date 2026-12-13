"""Generate NOVA's custom .ico icon and install Windows Desktop & Start Menu shortcuts."""

from __future__ import annotations

from pathlib import Path

from nova.desktop.icon import generate_nova_ico


def install_windows_shortcuts(project_root: Path | None = None) -> dict[str, str]:
    """Create Desktop and Start Menu .lnk shortcuts launching NOVA via pythonw.exe."""
    import win32com.client

    root = (project_root or Path(__file__).resolve().parents[1]).resolve()
    pythonw = root / ".venv" / "Scripts" / "pythonw.exe"
    if not pythonw.exists():
        raise FileNotFoundError(f"Expected virtualenv pythonw.exe at: {pythonw}")

    ico_path = generate_nova_ico(root / "assets" / "nova.ico")

    shell = win32com.client.Dispatch("WScript.Shell")
    desktop_dir = Path(str(shell.SpecialFolders("Desktop")))
    start_menu_dir = Path(str(shell.SpecialFolders("Programs")))

    created: dict[str, str] = {"icon": str(ico_path)}

    for label, target_dir in [("desktop", desktop_dir), ("start_menu", start_menu_dir)]:
        if not target_dir.exists():
            continue
        lnk_path = target_dir / "NOVA.lnk"
        shortcut = shell.CreateShortCut(str(lnk_path))
        shortcut.TargetPath = str(pythonw)
        shortcut.Arguments = "-m nova.desktop.launcher"
        shortcut.WorkingDirectory = str(root)
        shortcut.IconLocation = f"{ico_path},0"
        shortcut.Description = "NOVA — Personal AI Computer Agent"
        shortcut.WindowStyle = 1
        shortcut.save()
        created[label] = str(lnk_path)

    return created


if __name__ == "__main__":
    result = install_windows_shortcuts()
    for k, v in result.items():
        print(f"{k}: {v}")
