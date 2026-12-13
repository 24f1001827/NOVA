"""Zero-elevation global Windows hotkey polling, console Enter trigger, and QuickEdit guard."""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Iterator
from contextlib import contextmanager

# Win32 Virtual-Key Codes
_VK_MAP: dict[str, tuple[int, ...]] = {
    "ctrl+space": (0x11, 0x20),
    "alt+space": (0x12, 0x20),
    "ctrl+shift": (0x11, 0x10),
    "f8": (0x77,),
    "f9": (0x78,),
    "f10": (0x79,),
    "right_ctrl": (0xA3,),
    "rctrl": (0xA3,),
    "esc": (0x1B,),
}

_STD_INPUT_HANDLE = -10
_ENABLE_QUICK_EDIT_MODE = 0x0040
_ENABLE_EXTENDED_FLAGS = 0x0080


@contextmanager
def disable_windows_console_quickedit() -> Iterator[None]:
    """Prevent mouse clicks inside the Windows console from freezing stdout/Ctrl+C (QuickEdit)."""
    if sys.platform != "win32":
        yield
        return

    kernel32 = ctypes.windll.kernel32
    handle = kernel32.GetStdHandle(_STD_INPUT_HANDLE)
    orig_mode = ctypes.c_uint32()
    if not handle or not kernel32.GetConsoleMode(handle, ctypes.byref(orig_mode)):
        yield
        return

    new_mode = (orig_mode.value & ~_ENABLE_QUICK_EDIT_MODE) | _ENABLE_EXTENDED_FLAGS
    kernel32.SetConsoleMode(handle, new_mode)
    try:
        yield
    finally:
        kernel32.SetConsoleMode(handle, orig_mode.value)


def drain_console_enter_pressed() -> bool:
    """Non-blocking check for Enter/Space inside the terminal while preserving Ctrl+C."""
    if sys.platform != "win32":
        return False
    import msvcrt

    triggered = False
    while msvcrt.kbhit():
        ch = msvcrt.getwch()
        # msvcrt.getwch() captures Ctrl+C as '\x03' instead of SIGINT — re-raise explicitly!
        if ch == "\x03":
            raise KeyboardInterrupt
        # Skip second code of two-byte function/arrow keys (0x00 or 0xe0 prefix)
        if ch in {"\x00", "\xe0"} and msvcrt.kbhit():
            msvcrt.getwch()
            continue
        if ch in {"\r", "\n", " "}:
            triggered = True
    return triggered


class GlobalHotkey:
    """Global Windows hotkey detector (no Admin required) + local console Enter/Space fallback."""

    def __init__(self, hotkey_spec: str = "ctrl+space") -> None:
        normalized = hotkey_spec.strip().lower()
        if normalized not in _VK_MAP:
            supported = ", ".join(sorted(k for k in _VK_MAP if k != "esc"))
            raise ValueError(
                f"Unsupported hotkey '{hotkey_spec}'. Choose one of: {supported}"
            )
        self.label = normalized.upper()
        self._vks = _VK_MAP[normalized]

    def is_pressed(self) -> bool:
        """Return True if all keys in the global hotkey chord are currently held down."""
        if sys.platform != "win32":
            return False
        user32 = ctypes.windll.user32
        return all(bool(user32.GetAsyncKeyState(vk) & 0x8000) for vk in self._vks)

    def check_triggered(self) -> tuple[bool, bool]:
        """Return (triggered, via_console_key). Checks both global hotkey and terminal Enter/Space."""
        console_hit = drain_console_enter_pressed()
        if self.is_pressed():
            return True, False
        if console_hit:
            return True, True
        return False, False
