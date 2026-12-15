"""Native everyday OS utility tools: Timers, Stopwatch, Screen Brightness & Gated Power Actions."""

from __future__ import annotations

import ctypes
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from nova.core.registry import ToolRegistry
from nova.core.types import RiskTier


def _fmt_duration(seconds: float) -> str:
    total = max(0.0, seconds)
    mins, secs = divmod(total, 60.0)
    hours, mins = divmod(int(mins), 60)
    if hours:
        return f"{hours:02d}:{mins:02d}:{secs:05.2f}"
    return f"{mins:02d}:{secs:05.2f}"


@dataclass
class _ActiveTimer:
    timer_id: str
    label: str
    duration_seconds: int
    started_mono: float
    ends_at_iso: str
    timer_obj: threading.Timer


@dataclass
class _StopwatchState:
    running: bool = False
    started_mono: float = 0.0
    accumulated_seconds: float = 0.0
    laps: list[str] = field(default_factory=list)

    def elapsed(self) -> float:
        if self.running:
            return self.accumulated_seconds + (time.monotonic() - self.started_mono)
        return self.accumulated_seconds


class UtilityStateManager:
    """In-process manager for native timers and stopwatch (zero fragile UIA clicking)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._timers: dict[str, _ActiveTimer] = {}
        self.stopwatch = _StopwatchState()

    def _on_timer_complete(self, timer_id: str, label: str) -> None:
        with self._lock:
            self._timers.pop(timer_id, None)
        if sys.platform == "win32":
            import winsound

            try:
                winsound.MessageBeep(winsound.MB_ICONASTERISK)
            except Exception:  # noqa: BLE001, S110
                pass

    def create_timer(self, duration_seconds: int, label: str = "Timer") -> dict[str, Any]:
        if duration_seconds <= 0 or duration_seconds > 86400:
            raise ValueError("duration_seconds must be between 1 and 86400 (24 hours).")
        tid = f"tmr_{uuid.uuid4().hex[:6]}"
        clean_label = (label or "Timer").strip()[:80]
        ends_at = (datetime.now(UTC) + timedelta(seconds=duration_seconds)).isoformat(
            timespec="seconds"
        )
        t_obj = threading.Timer(
            float(duration_seconds),
            self._on_timer_complete,
            args=(tid, clean_label),
        )
        t_obj.daemon = True
        entry = _ActiveTimer(
            timer_id=tid,
            label=clean_label,
            duration_seconds=duration_seconds,
            started_mono=time.monotonic(),
            ends_at_iso=ends_at,
            timer_obj=t_obj,
        )
        with self._lock:
            self._timers[tid] = entry
        t_obj.start()
        return {
            "timer_id": tid,
            "label": clean_label,
            "duration_seconds": duration_seconds,
            "ends_at": ends_at,
            "status": "running",
        }

    def list_timers(self) -> list[dict[str, Any]]:
        now = time.monotonic()
        with self._lock:
            items = list(self._timers.values())
        return [
            {
                "timer_id": t.timer_id,
                "label": t.label,
                "duration_seconds": t.duration_seconds,
                "remaining_seconds": max(0, round(t.duration_seconds - (now - t.started_mono))),
                "ends_at": t.ends_at_iso,
            }
            for t in items
        ]

    def cancel_timer(self, timer_id: str) -> dict[str, Any]:
        with self._lock:
            entry = self._timers.pop(timer_id.strip(), None)
        if entry is None:
            return {"cancelled": False, "timer_id": timer_id, "reason": "Timer not found."}
        entry.timer_obj.cancel()
        return {"cancelled": True, "timer_id": entry.timer_id, "label": entry.label}


def register_utility_tools(registry: ToolRegistry) -> UtilityStateManager:
    """Register native timers, stopwatch, display brightness, and gated power controls."""
    manager = UtilityStateManager()

    @registry.tool(risk=RiskTier.REVERSIBLE, category="utilities")
    def set_timer(duration_seconds: int, label: str = "Timer") -> dict[str, Any]:
        """Start a native countdown timer with a completion chime (no GUI clicking required).

        Args:
            duration_seconds: Countdown duration in seconds (1 to 86400).
            label: Optional name for the timer (e.g. 'Tea', 'Break').
        """
        return manager.create_timer(duration_seconds=duration_seconds, label=label)

    @registry.tool(risk=RiskTier.READ_ONLY, category="utilities")
    def list_timers() -> dict[str, Any]:
        """List all currently running NOVA countdown timers and their remaining time."""
        timers = manager.list_timers()
        return {"count": len(timers), "timers": timers}

    @registry.tool(risk=RiskTier.REVERSIBLE, category="utilities")
    def cancel_timer(timer_id: str) -> dict[str, Any]:
        """Cancel an active NOVA countdown timer by its timer_id.

        Args:
            timer_id: Timer identifier returned by set_timer or list_timers.
        """
        return manager.cancel_timer(timer_id)

    @registry.tool(risk=RiskTier.REVERSIBLE, category="utilities")
    def control_stopwatch(action: str = "start") -> dict[str, Any]:
        """Control NOVA's built-in high-precision stopwatch in one call.

        Args:
            action: One of 'start', 'lap', 'stop', 'status', or 'reset'.
        """
        act = (action or "status").strip().lower()
        sw = manager.stopwatch
        if act == "start":
            if not sw.running:
                sw.started_mono = time.monotonic()
                sw.running = True
        elif act == "lap":
            lap_str = _fmt_duration(sw.elapsed())
            sw.laps.append(lap_str)
        elif act == "stop":
            if sw.running:
                sw.accumulated_seconds += time.monotonic() - sw.started_mono
                sw.running = False
        elif act == "reset":
            sw.running = False
            sw.started_mono = 0.0
            sw.accumulated_seconds = 0.0
            sw.laps.clear()
        elif act != "status":
            raise ValueError("action must be one of: 'start', 'lap', 'stop', 'status', 'reset'.")

        elapsed = sw.elapsed()
        return {
            "action": act,
            "running": sw.running,
            "elapsed_seconds": round(elapsed, 2),
            "elapsed_formatted": _fmt_duration(elapsed),
            "laps": list(sw.laps),
        }

    @registry.tool(risk=RiskTier.REVERSIBLE, category="utilities")
    def set_screen_brightness(level: int) -> dict[str, Any]:
        """Set the Windows laptop screen brightness to an exact percentage (0 to 100).

        Args:
            level: Target brightness percentage (0 to 100).
        """
        if sys.platform != "win32":
            raise RuntimeError("Screen brightness control is only supported on Windows.")
        pct = max(0, min(100, int(level)))
        ps = (
            f"(Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightnessMethods)"
            f".WmiSetBrightness(1, {pct})"
        )
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True,
            text=True,
            timeout=6,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"Could not set brightness (desktop monitors may not support WMI): {proc.stderr.strip()}"
            )
        return {"brightness_percent": pct, "verification_status": "passed"}

    @registry.tool(risk=RiskTier.CONFIRM_REQUIRED, category="utilities")
    def system_power_action(action: str) -> dict[str, Any]:
        """Perform a user-confirmed Windows power action ('lock' or 'sleep').

        Args:
            action: One of 'lock' (lock screen immediately) or 'sleep' (put PC to sleep).
        """
        if sys.platform != "win32":
            raise RuntimeError("Windows power actions are only supported on Windows.")
        act = (action or "").strip().lower()
        if act == "lock":
            ok = bool(ctypes.windll.user32.LockWorkStation())
            return {"action": "lock", "executed": ok}
        if act == "sleep":
            ok = bool(ctypes.windll.powrprof.SetSuspendState(0, 1, 0))
            return {"action": "sleep", "executed": ok}
        raise ValueError("action must be 'lock' or 'sleep'.")

    return manager
