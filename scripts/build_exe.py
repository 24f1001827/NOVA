"""Build a standalone Windows GUI executable (`dist/NOVA/NOVA.exe`) via PyInstaller.

Usage:
    uv pip install pyinstaller
    uv run --no-sync python scripts/build_exe.py
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from nova.desktop.icon import generate_nova_ico


def build_windows_exe(project_root: Path | None = None) -> Path:
    root = (project_root or Path(__file__).resolve().parents[1]).resolve()
    ico_path = generate_nova_ico(root / "assets" / "nova.ico")
    entry = root / "src" / "nova" / "desktop" / "launcher.py"

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--windowed",
        "--name",
        "NOVA",
        "--icon",
        str(ico_path),
        "--add-data",
        f"{root / '.env.example'};.",
        "--add-data",
        f"{ico_path};assets",
        "--hidden-import",
        "win32com.client",
        "--hidden-import",
        "pythoncom",
        "--hidden-import",
        "comtypes",
        "--hidden-import",
        "uiautomation",
        "--collect-data",
        "playwright",
        "--collect-binaries",
        "playwright",
        "--collect-submodules",
        "nova",
        str(entry),
    ]
    subprocess.run(cmd, cwd=root, check=True)
    exe_path = root / "dist" / "NOVA" / "NOVA.exe"
    if not exe_path.exists():
        raise FileNotFoundError(f"Expected built executable at {exe_path}")
    return exe_path


if __name__ == "__main__":
    built = build_windows_exe()
    print(f"Built standalone executable: {built}")
