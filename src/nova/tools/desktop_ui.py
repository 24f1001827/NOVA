"""Windows UI Automation (Accessibility Tree), keyboard input, and media/volume control tools."""

from __future__ import annotations

import contextlib
import ctypes
import sys
import time
from typing import Any, ClassVar

from nova.core.registry import ToolRegistry
from nova.core.types import RiskTier
from nova.tools.windows import _find_best_window

if sys.platform == "win32":
    import win32api
    import win32con
    import win32gui

# Win32 Media & Volume Virtual-Key Codes
_MEDIA_VK_MAP: dict[str, int] = {
    "mute": 0xAD,
    "unmute": 0xAD,
    "toggle_mute": 0xAD,
    "volume_down": 0xAE,
    "volume_up": 0xAF,
    "next_track": 0xB0,
    "prev_track": 0xB1,
    "previous_track": 0xB1,
    "stop_media": 0xB2,
    "play_pause": 0xB3,
    "play": 0xB3,
    "pause": 0xB3,
}

_HOTKEY_VK_MAP: dict[str, int] = {
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "shift": 0x10,
    "win": 0x5B,
    "enter": 0x0D,
    "return": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    "tab": 0x09,
    "space": 0x20,
    "backspace": 0x08,
    "delete": 0x2E,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "f4": 0x73,
    "f5": 0x74,
}

_INTERACTIVE_UIA_TYPES = {
    "ButtonControl",
    "EditControl",
    "MenuItemControl",
    "TabItemControl",
    "HyperlinkControl",
    "CheckBoxControl",
    "RadioButtonControl",
    "ComboBoxControl",
    "ListItemControl",
}


def _require_windows() -> None:
    if sys.platform != "win32":
        raise RuntimeError("Desktop UI Automation tools require Windows.")


def _get_core_audio_endpoint() -> Any:
    """Bind Windows Core Audio IAudioEndpointVolume for exact 0-100% volume & mute control."""
    import comtypes
    from comtypes import CLSCTX_ALL, COMMETHOD, GUID, IUnknown

    class _IAudioEndpointVolume(IUnknown):
        _iid_ = GUID("{5CDF2C82-841E-4546-9722-0CF74078229A}")
        _methods_: ClassVar[list[Any]] = [
            COMMETHOD([], ctypes.HRESULT, "RegisterControlChangeNotify", (["in"], ctypes.c_void_p, "p")),
            COMMETHOD([], ctypes.HRESULT, "UnregisterControlChangeNotify", (["in"], ctypes.c_void_p, "p")),
            COMMETHOD([], ctypes.HRESULT, "GetChannelCount", (["out"], ctypes.POINTER(ctypes.c_uint), "n")),
            COMMETHOD([], ctypes.HRESULT, "SetMasterVolumeLevel", (["in"], ctypes.c_float, "f"), (["in"], ctypes.c_void_p, "g")),
            COMMETHOD([], ctypes.HRESULT, "SetMasterVolumeLevelScalar", (["in"], ctypes.c_float, "f"), (["in"], ctypes.c_void_p, "g")),
            COMMETHOD([], ctypes.HRESULT, "GetMasterVolumeLevel", (["out"], ctypes.POINTER(ctypes.c_float), "f")),
            COMMETHOD([], ctypes.HRESULT, "GetMasterVolumeLevelScalar", (["out"], ctypes.POINTER(ctypes.c_float), "f")),
            COMMETHOD([], ctypes.HRESULT, "SetChannelVolumeLevel", (["in"], ctypes.c_uint, "c"), (["in"], ctypes.c_float, "f"), (["in"], ctypes.c_void_p, "g")),
            COMMETHOD([], ctypes.HRESULT, "SetChannelVolumeLevelScalar", (["in"], ctypes.c_uint, "c"), (["in"], ctypes.c_float, "f"), (["in"], ctypes.c_void_p, "g")),
            COMMETHOD([], ctypes.HRESULT, "GetChannelVolumeLevel", (["in"], ctypes.c_uint, "c"), (["out"], ctypes.POINTER(ctypes.c_float), "f")),
            COMMETHOD([], ctypes.HRESULT, "GetChannelVolumeLevelScalar", (["in"], ctypes.c_uint, "c"), (["out"], ctypes.POINTER(ctypes.c_float), "f")),
            COMMETHOD([], ctypes.HRESULT, "SetMute", (["in"], ctypes.c_int, "m"), (["in"], ctypes.c_void_p, "g")),
            COMMETHOD([], ctypes.HRESULT, "GetMute", (["out"], ctypes.POINTER(ctypes.c_int), "m")),
        ]

    class _IMMDevice(IUnknown):
        _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
        _methods_: ClassVar[list[Any]] = [
            COMMETHOD(
                [],
                ctypes.HRESULT,
                "Activate",
                (["in"], ctypes.POINTER(GUID), "iid"),
                (["in"], ctypes.c_uint, "clsctx"),
                (["in"], ctypes.c_void_p, "params"),
                (["out"], ctypes.POINTER(ctypes.POINTER(IUnknown)), "iface"),
            ),
        ]

    class _IMMDeviceEnumerator(IUnknown):
        _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
        _methods_: ClassVar[list[Any]] = [
            COMMETHOD([], ctypes.HRESULT, "EnumAudioEndpoints", (["in"], ctypes.c_uint, "df"), (["in"], ctypes.c_uint, "st"), (["out"], ctypes.POINTER(ctypes.c_void_p), "col")),
            COMMETHOD([], ctypes.HRESULT, "GetDefaultAudioEndpoint", (["in"], ctypes.c_uint, "df"), (["in"], ctypes.c_uint, "role"), (["out"], ctypes.POINTER(ctypes.POINTER(_IMMDevice)), "dev")),
        ]

    enum = comtypes.CoCreateInstance(
        GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}"),
        _IMMDeviceEnumerator,
        CLSCTX_ALL,
    )
    dev = enum.GetDefaultAudioEndpoint(0, 1)  # eRender=0, eMultimedia=1
    iface = dev.Activate(ctypes.byref(_IAudioEndpointVolume._iid_), CLSCTX_ALL, None)
    return iface.QueryInterface(_IAudioEndpointVolume)


def get_windows_volume_state() -> dict[str, Any]:
    """Read exact current Windows master volume percentage (0-100) and mute state."""
    import comtypes

    comtypes.CoInitialize()
    try:
        ep = _get_core_audio_endpoint()
        return {
            "volume_percent": round(float(ep.GetMasterVolumeLevelScalar()) * 100),
            "muted": bool(ep.GetMute()),
        }
    finally:
        comtypes.CoUninitialize()


def _tap_vk(vk: int) -> None:
    win32api.keybd_event(vk, 0, 0, 0)
    time.sleep(0.015)
    win32api.keybd_event(vk, 0, win32con.KEYEVENTF_KEYUP, 0)


def _focus_hwnd(hwnd: int) -> None:
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    try:
        win32gui.SetForegroundWindow(hwnd)
    except win32gui.error:
        win32api.keybd_event(win32con.VK_MENU, 0, 0, 0)
        win32api.keybd_event(win32con.VK_MENU, 0, win32con.KEYEVENTF_KEYUP, 0)
        with contextlib.suppress(win32gui.error):
            win32gui.SetForegroundWindow(hwnd)
    time.sleep(0.12)


def collect_window_uia_controls(
    hwnd: int,
    *,
    max_controls: int = 45,
) -> list[dict[str, Any]]:
    """List interactive controls of a window via ONE bulk cached UIA query (fast on deep XAML apps)."""
    import uiautomation as auto

    with auto.UIAutomationInitializerInThread():
        entries = _bulk_index_controls(hwnd)

    return [
        {
            "type": e["type"],
            "name": e["name"][:80],
            "automation_id": e["automation_id"][:50] if e["automation_id"] else None,
        }
        for e in entries[:max_controls]
    ]


# Integer UIA ControlType IDs for interactive controls
_INTERACTIVE_UIA_TYPE_IDS: dict[int, str] = {
    50000: "Button",
    50004: "Edit",
    50011: "MenuItem",
    50019: "TabItem",
    50005: "Hyperlink",
    50002: "CheckBox",
    50013: "RadioButton",
    50003: "ComboBox",
    50007: "ListItem",
    50031: "SplitButton",
}

_UIA_TREESCOPE_DESCENDANTS = 4


def _bulk_index_controls(hwnd: int) -> list[dict[str, Any]]:
    """Fetch every interactive, on-screen control in a window with a single cross-process call.

    Uses IUIAutomationElement::FindAllBuildCache so names/types/ids come back pre-cached,
    instead of thousands of per-node COM round-trips while walking deep XAML trees.
    Must be called inside a UIAutomationInitializerInThread block.
    """
    import uiautomation as auto

    uia = auto.uiautomation._AutomationClient.instance().IUIAutomation
    root = auto.ControlFromHandle(hwnd)
    if not root:
        return []

    cache = uia.CreateCacheRequest()
    for prop in (
        auto.PropertyId.NameProperty,
        auto.PropertyId.AutomationIdProperty,
        auto.PropertyId.ControlTypeProperty,
        auto.PropertyId.IsOffscreenProperty,
        auto.PropertyId.IsEnabledProperty,
    ):
        cache.AddProperty(prop)

    condition = None
    for type_id in _INTERACTIVE_UIA_TYPE_IDS:
        cond = uia.CreatePropertyCondition(auto.PropertyId.ControlTypeProperty, type_id)
        condition = cond if condition is None else uia.CreateOrCondition(condition, cond)

    found = root.Element.FindAllBuildCache(_UIA_TREESCOPE_DESCENDANTS, condition, cache)
    entries: list[dict[str, Any]] = []
    for i in range(found.Length):
        elem = found.GetElement(i)
        with contextlib.suppress(Exception):
            if elem.CachedIsOffscreen or not elem.CachedIsEnabled:
                continue
            name = (elem.CachedName or "").strip()
            aid = (elem.CachedAutomationId or "").strip()
            if not name and not aid:
                continue
            entries.append(
                {
                    "type": _INTERACTIVE_UIA_TYPE_IDS.get(elem.CachedControlType, "Control"),
                    "name": name,
                    "automation_id": aid,
                    "element": elem,
                }
            )
    return entries


def match_control(entries: list[dict[str, Any]], query: str) -> dict[str, Any] | None:
    """Pick the best control for a query: exact name/id > startswith > substring (shortest wins)."""
    needle = query.strip().lower()
    if not needle:
        return None
    exact = [
        e for e in entries
        if e["name"].lower() == needle or e["automation_id"].lower() == needle
    ]
    if exact:
        return exact[0]
    prefix = [e for e in entries if e["name"].lower().startswith(needle)]
    if prefix:
        return min(prefix, key=lambda e: len(e["name"]))
    partial = [
        e for e in entries
        if needle in e["name"].lower() or (e["automation_id"] and needle in e["automation_id"].lower())
    ]
    return min(partial, key=lambda e: len(e["name"])) if partial else None


def _read_result_display(hwnd: int) -> str | None:
    """Fast single-IPC readout of any result/display TextControl (e.g. Windows CalculatorResults)."""
    import uiautomation as auto

    uia = auto.uiautomation._AutomationClient.instance().IUIAutomation
    root = auto.ControlFromHandle(hwnd)
    if not root:
        return None

    cache = uia.CreateCacheRequest()
    cache.AddProperty(auto.PropertyId.NameProperty)
    cache.AddProperty(auto.PropertyId.AutomationIdProperty)
    cond = uia.CreatePropertyCondition(auto.PropertyId.ControlTypeProperty, 50020)  # TextControl
    found = root.Element.FindAllBuildCache(_UIA_TREESCOPE_DESCENDANTS, cond, cache)
    for i in range(found.Length):
        elem = found.GetElement(i)
        with contextlib.suppress(Exception):
            aid = (elem.CachedAutomationId or "").lower()
            name = (elem.CachedName or "").strip()
            if name and any(k in aid for k in ("result", "display", "expression", "output")):
                return name[:120]
    return None


def _invoke_element(elem: Any) -> str:
    """Invoke a cached UIA element without moving the mouse; fall back to a click."""
    import uiautomation as auto

    ctrl = auto.Control.CreateControlFromElement(elem)
    with contextlib.suppress(Exception):
        pattern = ctrl.GetInvokePattern()
        if pattern:
            pattern.Invoke()
            return "UIA_InvokePattern"
    with contextlib.suppress(Exception):
        sel = ctrl.GetSelectionItemPattern()
        if sel:
            sel.Select()
            return "UIA_SelectionItem"
    ctrl.Click(simulateMove=False)
    return "UIA_Click"


def register_desktop_ui_tools(registry: ToolRegistry) -> None:
    """Register Windows UI Automation, media/volume, and keyboard interaction tools."""

    @registry.tool(risk=RiskTier.READ_ONLY, category="desktop_ui")
    def inspect_window_controls(
        window_query: str = "",
        max_controls: int = 45,
    ) -> dict[str, Any]:
        """Inspect interactive UI buttons, inputs, tabs, and menus inside an open Windows app.

        Args:
            window_query: Window title or process substring (leave empty for active foreground window).
            max_controls: Maximum interactive accessibility controls to list.
        """
        _require_windows()
        if window_query.strip():
            win = _find_best_window(window_query)
            hwnd = int(win["hwnd"])
            title = str(win["title"])
        else:
            hwnd = int(win32gui.GetForegroundWindow())
            if not hwnd or not win32gui.IsWindow(hwnd):
                raise LookupError("No active foreground window detected.")
            title = win32gui.GetWindowText(hwnd)

        cap = max(5, min(max_controls, 100))
        controls = collect_window_uia_controls(hwnd, max_controls=cap)
        return {
            "window": title,
            "hwnd": hwnd,
            "control_count": len(controls),
            "controls": controls,
        }

    @registry.tool(risk=RiskTier.REVERSIBLE, category="desktop_ui")
    def click_window_control(
        window_query: str,
        control_names: list[str] | None = None,
        control_name: str = "",
    ) -> dict[str, Any]:
        """Click one or a sequence of UI controls inside a Windows app in a single fast batch call.

        Args:
            window_query: Target window title or process substring (e.g. 'Calculator', 'Notepad').
            control_names: Ordered list of control names/IDs to click in one fast batch (e.g. ['Seven', 'Plus', 'Eight', 'Equals']).
            control_name: Optional single control name if clicking only one button.
        """
        _require_windows()
        import uiautomation as auto

        targets = [c.strip() for c in (control_names or []) if c and c.strip()]
        if not targets and control_name.strip():
            targets = [control_name.strip()]
        if not targets:
            raise ValueError("Provide 'control_names' (list of button names) or 'control_name'.")

        win = _find_best_window(window_query)
        hwnd = int(win["hwnd"])
        _focus_hwnd(hwnd)

        clicked_log: list[dict[str, str]] = []
        display_readout: str | None = None

        with auto.UIAutomationInitializerInThread():
            # Index all interactive controls ONCE in a single bulk C++ COM call (~20ms)
            entries = _bulk_index_controls(hwnd)
            if not entries:
                raise LookupError(f"No interactive UIA controls found in '{win['title']}'.")

            for idx, target_name in enumerate(targets):
                matched = match_control(entries, target_name)
                if matched is None and idx > 0:
                    # Re-index once in case a previous click opened a new menu/dialog
                    time.sleep(0.08)
                    entries = _bulk_index_controls(hwnd)
                    matched = match_control(entries, target_name)
                if matched is None:
                    available = [e["name"] for e in entries[:25] if e["name"]]
                    raise LookupError(
                        f"Control '{target_name}' not found in '{win['title']}'. "
                        f"Sample available controls: {available}"
                    )

                method = _invoke_element(matched["element"])
                clicked_log.append(
                    {
                        "requested": target_name,
                        "matched": matched["name"] or matched["automation_id"],
                        "type": matched["type"],
                        "method": method,
                    }
                )
                if idx + 1 < len(targets):
                    time.sleep(0.025)

            time.sleep(0.04)
            display_readout = _read_result_display(hwnd)

        result: dict[str, Any] = {
            "window": win["title"],
            "clicked_count": len(clicked_log),
            "clicked": clicked_log,
        }
        if display_readout:
            result["display_readout"] = display_readout
        return result

    @registry.tool(risk=RiskTier.REVERSIBLE, category="desktop_ui")
    def control_media_and_volume(
        action: str,
        level: int | None = None,
        steps: int = 3,
    ) -> dict[str, Any]:
        """Set exact Windows volume (0-100%), read volume, mute/unmute, or control media playback.

        Args:
            action: One of 'set_volume', 'get_volume', 'volume_up', 'volume_down', 'mute', 'unmute', 'toggle_mute', 'play_pause', 'next_track', 'prev_track'.
            level: Exact target volume percentage (0-100) when action is 'set_volume' (e.g. 90).
            steps: Number of 2% increments when action is 'volume_up' or 'volume_down'.
        """
        _require_windows()
        import comtypes

        act = action.strip().lower()
        if act in {"get_volume", "set_volume", "volume_up", "volume_down", "mute", "unmute", "toggle_mute"}:
            comtypes.CoInitialize()
            try:
                ep = _get_core_audio_endpoint()
                prev_pct = round(float(ep.GetMasterVolumeLevelScalar()) * 100)
                prev_muted = bool(ep.GetMute())

                if act == "get_volume":
                    return {"volume_percent": prev_pct, "muted": prev_muted}
                if act == "set_volume":
                    if level is None:
                        raise ValueError("Specify 'level' (0-100) for action='set_volume'.")
                    clamped = max(0, min(100, int(level)))
                    ep.SetMasterVolumeLevelScalar(clamped / 100.0, None)
                    if clamped > 0 and prev_muted:
                        ep.SetMute(0, None)
                elif act == "volume_up":
                    delta = max(1, min(steps, 50)) * 2
                    target_pct = min(100, prev_pct + delta)
                    ep.SetMasterVolumeLevelScalar(target_pct / 100.0, None)
                    if prev_muted:
                        ep.SetMute(0, None)
                elif act == "volume_down":
                    delta = max(1, min(steps, 50)) * 2
                    target_pct = max(0, prev_pct - delta)
                    ep.SetMasterVolumeLevelScalar(target_pct / 100.0, None)
                elif act == "mute":
                    ep.SetMute(1, None)
                elif act == "unmute":
                    ep.SetMute(0, None)
                elif act == "toggle_mute":
                    ep.SetMute(0 if prev_muted else 1, None)

                new_pct = round(float(ep.GetMasterVolumeLevelScalar()) * 100)
                new_muted = bool(ep.GetMute())
                return {
                    "action": act,
                    "previous_volume_percent": prev_pct,
                    "current_volume_percent": new_pct,
                    "muted": new_muted,
                }
            finally:
                comtypes.CoUninitialize()

        vk = _MEDIA_VK_MAP.get(act)
        if vk is None:
            valid = "set_volume, get_volume, volume_up, volume_down, mute, unmute, play_pause, next_track, prev_track"
            raise ValueError(f"Unsupported media/volume action '{action}'. Choose from: {valid}")

        _tap_vk(vk)
        return {"action": act, "executed": True}

    @registry.tool(risk=RiskTier.CONFIRM_REQUIRED, category="desktop_ui")
    def send_keyboard_input(
        window_query: str,
        text: str = "",
        hotkey: str = "",
    ) -> dict[str, Any]:
        """Focus a specific Windows application and type text or press a keyboard shortcut.

        Args:
            window_query: Target window title or process substring to receive the keystrokes.
            text: Optional plain text string to type into the focused window.
            hotkey: Optional key chord such as 'ctrl+s', 'ctrl+c', 'enter', or 'esc'.
        """
        _require_windows()
        import uiautomation as auto

        if not text and not hotkey:
            raise ValueError("Specify 'text' to type and/or 'hotkey' chord to press.")

        win = _find_best_window(window_query)
        _focus_hwnd(int(win["hwnd"]))

        if text:
            with auto.UIAutomationInitializerInThread():
                auto.SendKeys(text, interval=0.01)

        if hotkey:
            parts = [p.strip().lower() for p in hotkey.split("+") if p.strip()]
            vks: list[int] = []
            for p in parts:
                if p in _HOTKEY_VK_MAP:
                    vks.append(_HOTKEY_VK_MAP[p])
                elif len(p) == 1 and p.isalnum():
                    vks.append(ord(p.upper()))
                else:
                    raise ValueError(f"Unrecognized key '{p}' in hotkey '{hotkey}'.")

            for vk in vks:
                win32api.keybd_event(vk, 0, 0, 0)
            time.sleep(0.03)
            for vk in reversed(vks):
                win32api.keybd_event(vk, 0, win32con.KEYEVENTF_KEYUP, 0)

        return {
            "window": win["title"],
            "typed_chars": len(text),
            "pressed_hotkey": hotkey or None,
        }
