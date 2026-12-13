"""Silent pythonw.exe entry point for the NOVA Windows Desktop Application."""

from __future__ import annotations

import ctypes
import sys
import traceback
from pathlib import Path

from PySide6.QtWidgets import QApplication, QMessageBox

from nova.config import load_settings
from nova.core.engine import NovaEngine
from nova.desktop.app_window import launch_desktop_app


def _set_windows_app_id() -> None:
    """Assign an explicit Windows AppUserModelID so Taskbar shows NOVA's custom icon."""
    import contextlib

    if sys.platform != "win32":
        return
    with contextlib.suppress(Exception):
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "AshmitGhose.NOVA.Desktop.1"
        )


def _acquire_single_instance_mutex() -> object | None:
    """Acquire an atomic Windows Named Mutex so two NOVA background processes can never coexist."""
    if sys.platform != "win32":
        return True
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateMutexW(None, False, "Local\\NOVA_Desktop_SingleInstance_Mutex_v1")
    # ERROR_ALREADY_EXISTS = 183
    if kernel32.GetLastError() == 183:
        if handle:
            kernel32.CloseHandle(handle)
        return None
    return handle


def main() -> None:
    _set_windows_app_id()
    start_hud = "--hud" in sys.argv
    start_tray = "--tray" in sys.argv

    # Atomic OS-level check: if NOVA is already running, wake it via IPC and exit immediately
    mutex_handle = _acquire_single_instance_mutex()
    if mutex_handle is None:
        from nova.desktop.app_window import _notify_existing_instance

        qt_app = QApplication.instance() or QApplication(sys.argv)
        wake_cmd = b"HUD" if start_hud else (b"TRAY" if start_tray else b"SHOW")
        _notify_existing_instance(wake_cmd)
        qt_app.quit()
        return

    try:
        settings = load_settings()
        engine = NovaEngine(settings)
        # Do not fail on missing API keys — NovaDesktopApp opens the BYOK Setup Wizard cleanly!
        launch_desktop_app(
            engine,
            start_minimized_to_hud=start_hud,
            start_in_tray=start_tray,
        )
    except Exception as exc:  # noqa: BLE001
        log_dir = Path(__file__).resolve().parents[3] / ".nova_data"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = log_dir / "desktop_app.log"
        log_file.write_text(traceback.format_exc(), encoding="utf-8")

        qt_app = QApplication.instance() or QApplication(sys.argv)
        QMessageBox.critical(
            None,
            "NOVA Desktop Startup Error",
            f"Could not start NOVA Desktop:\n\n{exc}\n\nDetails saved to:\n{log_file}",
        )
        qt_app.quit()
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
