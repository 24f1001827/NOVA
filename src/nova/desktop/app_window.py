"""Modern obsidian PySide6 Desktop Application for NOVA with collapsible Mini-HUD."""

from __future__ import annotations

import contextlib
import ctypes
import json
import os
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtGui import QAction, QCloseEvent, QColor, QPainter, QRadialGradient
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QSystemTrayIcon,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from nova.core.engine import EngineTurnResult, NovaEngine
from nova.desktop.hud import (
    _STATE_COLORS,
    NovaFloatingHUD,
    _AgentWorker,
    _VoiceCaptureWorker,
)
from nova.desktop.icon import build_app_qicon
from nova.desktop.markdown_render import markdown_to_qt_html
from nova.desktop.orb_overlay import NovaStatusOrbOverlay
from nova.desktop.startup import is_windows_startup_enabled, set_windows_startup_enabled
from nova.voice.audio_io import BargeInAudioPlayer, MicrophoneRecorder
from nova.voice.hotkeys import GlobalHotkey
from nova.voice.local_wake import LocalWakeWordVerifier
from nova.voice.stt import build_stt_provider
from nova.voice.wake_word import WakeWordGate

_APP_STYLESHEET = """
* {
    font-family: 'Segoe UI Variable Text', 'Segoe UI', sans-serif;
}
QMainWindow, QWidget#rootWidget {
    background-color: #090a0f;
    color: #f4f4f5;
}
QFrame#sidebar {
    background-color: #0d0f16;
    border-right: 1px solid #1a1d28;
}
QLabel {
    color: #e4e4e7;
    background: transparent;
}
QPushButton#navBtn {
    text-align: left;
    padding: 10px 14px;
    border-radius: 9px;
    border: none;
    border-left: 3px solid transparent;
    background-color: transparent;
    color: #9ca3af;
    font-size: 13px;
    font-weight: 500;
}
QPushButton#navBtn:hover {
    background-color: #161924;
    color: #f4f4f5;
}
QPushButton#navBtn[active="true"] {
    background-color: #171d2c;
    border-left: 3px solid #38bdf8;
    color: #ffffff;
    font-weight: 600;
}
QPushButton {
    background-color: #181a22;
    color: #e4e4e7;
    border: 1px solid #272a36;
    border-radius: 8px;
    padding: 7px 14px;
    font-size: 12px;
    font-weight: 500;
}
QPushButton:hover {
    background-color: #222531;
    border-color: #3f4458;
    color: #ffffff;
}
QPushButton#primaryBtn {
    background-color: #2563eb;
    border: 1px solid #3b82f6;
    color: #ffffff;
    font-weight: 600;
}
QPushButton#primaryBtn:hover {
    background-color: #1d4ed8;
}
QPushButton#ghostBtn {
    background-color: transparent;
    border: 1px solid #232632;
    color: #a1a1aa;
    padding: 6px 12px;
    border-radius: 8px;
    font-size: 12px;
}
QPushButton#ghostBtn:hover {
    background-color: #181a22;
    color: #f4f4f5;
    border-color: #323646;
}
QPushButton#promptCard {
    background-color: #11131a;
    border: 1px solid #1e212d;
    border-radius: 12px;
    padding: 14px 16px;
    text-align: left;
    color: #d4d4d8;
    font-size: 13px;
    font-weight: 500;
}
QPushButton#promptCard:hover {
    background-color: #171a24;
    border-color: #38bdf8;
    color: #ffffff;
}
QFrame#composerFrame {
    background-color: #13151c;
    border: 1px solid #262936;
    border-radius: 16px;
}
QFrame#composerFrame:focus-within {
    border-color: #38bdf8;
}
QLineEdit#composerInput {
    background-color: transparent;
    color: #fafafa;
    border: none;
    padding: 6px 4px;
    font-size: 14px;
}
QPushButton#micBtn {
    background-color: #1c1f2b;
    border: 1px solid #2c3040;
    border-radius: 18px;
    color: #e4e4e7;
    font-size: 12px;
    font-weight: 600;
    padding: 0px 14px;
}
QPushButton#micBtn:hover {
    background-color: #272b3b;
    border-color: #38bdf8;
}
QPushButton#micBtn[recording="true"] {
    background-color: #dc2626;
    border-color: #ef4444;
    color: #ffffff;
}
QPushButton#sendCircleBtn {
    background-color: #f4f4f5;
    border: none;
    border-radius: 18px;
    color: #09090b;
    font-size: 15px;
    font-weight: 700;
}
QPushButton#sendCircleBtn:hover {
    background-color: #38bdf8;
    color: #09090b;
}
QLineEdit, QComboBox {
    background-color: #11131a;
    color: #f4f4f5;
    border: 1px solid #232632;
    border-radius: 8px;
    padding: 8px 12px;
    font-size: 13px;
}
QLineEdit:focus, QComboBox:focus {
    border: 1px solid #38bdf8;
}
QComboBox::drop-down {
    border: none;
    width: 24px;
}
QComboBox QAbstractItemView {
    background-color: #13151c;
    color: #f4f4f5;
    border: 1px solid #272a36;
    selection-background-color: #1e293b;
}
QTextBrowser {
    background-color: transparent;
    color: #e4e4e7;
    border: none;
    padding: 4px 8px;
    font-size: 14px;
}
QTableWidget {
    background-color: #0f1117;
    alternate-background-color: #13161f;
    color: #e4e4e7;
    border: 1px solid #1e212d;
    border-radius: 12px;
    gridline-color: transparent;
    selection-background-color: rgba(56, 189, 248, 0.18);
    selection-color: #ffffff;
    font-size: 12px;
    outline: none;
}
QTableWidget::item {
    padding: 8px 10px;
    border-bottom: 1px solid #181b24;
}
QHeaderView::section {
    background-color: #13151c;
    color: #71717a;
    padding: 9px 10px;
    border: none;
    border-bottom: 1px solid #1e212d;
    font-size: 11px;
    font-weight: 600;
    text-transform: uppercase;
}
QScrollBar:vertical {
    background: transparent;
    width: 7px;
    margin: 4px 2px;
}
QScrollBar::handle:vertical {
    background: #272a36;
    border-radius: 3px;
    min-height: 28px;
}
QScrollBar::handle:vertical:hover {
    background: #3f4458;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: transparent;
    height: 0px;
}
QScrollBar:horizontal {
    background: transparent;
    height: 7px;
}
QScrollBar::handle:horizontal {
    background: #272a36;
    border-radius: 3px;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    width: 0px;
}
"""


def _enable_windows_dark_titlebar(window: QMainWindow) -> None:
    """Apply native Windows 11 immersive dark titlebar so there is no white top chrome."""
    if sys.platform != "win32":
        return
    with contextlib.suppress(Exception):
        hwnd = int(window.winId())
        val = ctypes.c_int(1)
        # DWMWA_USE_IMMERSIVE_DARK_MODE = 20
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            hwnd, 20, ctypes.byref(val), ctypes.sizeof(val)
        )


def _list_windows_speakers() -> list[str]:
    """Return unique output speaker names from sounddevice (safe if audio unavailable)."""
    try:
        import sounddevice as sd

        seen: list[str] = []
        for dev in sd.query_devices():
            if dev.get("max_output_channels", 0) > 0:
                name = str(dev.get("name", "")).strip()
                if name and name not in seen:
                    seen.append(name)
        return seen
    except Exception:  # noqa: BLE001
        return []


def update_env_settings(env_path: Path, updates: dict[str, str]) -> None:
    """Safely upsert non-secret runtime settings in .env while preserving API keys & comments."""
    lines: list[str] = []
    if env_path.exists():
        lines = env_path.read_text(encoding="utf-8").splitlines()

    remaining = dict(updates)
    new_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            new_lines.append(line)
            continue
        key = stripped.split("=", 1)[0].strip()
        if key in remaining:
            new_lines.append(f"{key}={remaining.pop(key)}")
        else:
            new_lines.append(line)

    for key, val in remaining.items():
        new_lines.append(f"{key}={val}")

    env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")


class GlowingOrbWidget(QWidget):
    """Smooth radial-gradient glowing NOVA orb with subtle pulse animation."""

    def __init__(self, size: int = 28, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._size = size
        self._color = QColor("#22d3ee")
        self._pulse = 0.0
        self._pulse_dir = 1
        self._animating = False
        self.setFixedSize(size, size)

        self._timer = QTimer(self)
        self._timer.setInterval(45)
        self._timer.timeout.connect(self._tick)

    def set_state(self, state: str) -> None:
        self._color = QColor(_STATE_COLORS.get(state, "#22d3ee"))
        self._animating = state in {"listening", "thinking", "speaking", "approval"}
        if self._animating and not self._timer.isActive():
            self._timer.start()
        elif not self._animating:
            self._timer.stop()
            self._pulse = 0.0
        self.update()

    def _tick(self) -> None:
        self._pulse += 0.07 * self._pulse_dir
        if self._pulse >= 1.0:
            self._pulse = 1.0
            self._pulse_dir = -1
        elif self._pulse <= 0.0:
            self._pulse = 0.0
            self._pulse_dir = 1
        self.update()

    def paintEvent(self, _event: object) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = self._size / 2.0
        outer_r = c * (0.85 + 0.14 * self._pulse)

        grad = QRadialGradient(c, c, outer_r)
        core = QColor("#ffffff")
        mid = QColor(self._color)
        edge = QColor(self._color)
        edge.setAlpha(0)
        grad.setColorAt(0.0, core)
        grad.setColorAt(0.38, mid)
        grad.setColorAt(1.0, edge)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(grad)
        painter.drawEllipse(
            int(c - outer_r), int(c - outer_r), int(outer_r * 2), int(outer_r * 2)
        )
        painter.end()


def _greeting_text() -> str:
    hour = datetime.now().hour
    if hour < 12:
        return "Good morning"
    if hour < 17:
        return "Good afternoon"
    return "Good evening"


class _HandsFreeWakeWorker(QThread):
    """Always-on background Hands-Free & Wake-Word listener (runs even when hidden in tray)."""

    command_heard = Signal(str)
    wake_ping = Signal()
    status_changed = Signal(str, str)
    audio_level = Signal(float)

    def __init__(self, engine: NovaEngine) -> None:
        super().__init__()
        self.engine = engine
        self._stop_event = threading.Event()
        self._paused_event = threading.Event()
        self._gate = WakeWordGate(
            enabled=bool(engine.settings.wake_word.strip()),
            wake_phrase=engine.settings.wake_word.strip() or "hey nova",
            followup_window_seconds=engine.settings.conversation_timeout_seconds,
        )

    def extend_conversation_window(self) -> None:
        """Keep natural back-and-forth conversation open after NOVA speaks or is interrupted."""
        self._gate.followup_window_seconds = self.engine.settings.conversation_timeout_seconds
        self._gate.touch_active()

    def set_paused(self, paused: bool) -> None:
        if paused:
            self._paused_event.set()
        else:
            self._paused_event.clear()

    def request_stop(self) -> None:
        self._stop_event.set()
        self._paused_event.set()

    def run(self) -> None:
        recorder = MicrophoneRecorder(
            vad_threshold=self.engine.settings.vad_energy_threshold
        )
        # Keep warm STT HTTP client & 100% local on-device wake-word gatekeeper
        cached_stt: object | None = None
        cached_stt_key: tuple[str, str | None, str | None] | None = None
        local_wake = LocalWakeWordVerifier(model_size="tiny.en")

        while not self._stop_event.is_set():
            if self._paused_event.is_set():
                time.sleep(0.05)
                continue

            # Keep wake phrase & timeout synced if user edited Settings live
            live_wake = self.engine.settings.wake_word.strip()
            self._gate.enabled = bool(live_wake)
            if live_wake:
                self._gate.wake_phrase = live_wake.lower()
            self._gate.followup_window_seconds = self.engine.settings.conversation_timeout_seconds

            if self._gate.in_followup_window:
                idle_label = "In conversation (just speak)..."
            elif live_wake:
                idle_label = f"Listening for '{live_wake}'..."
            else:
                idle_label = "Hands-Free listening..."
            self.status_changed.emit("idle", idle_label)

            try:
                wav_bytes = recorder.record_hands_free_utterance(
                    cancel_check=lambda: self._stop_event.is_set() or self._paused_event.is_set(),
                    on_speech_start=lambda: self.status_changed.emit("listening", "Hearing you..."),
                    on_audio_level=self.audio_level.emit,
                    silence_stop_seconds=0.85,
                    max_utterance_seconds=16.0,
                )
                self.audio_level.emit(0.0)
                if not wav_bytes or self._stop_event.is_set() or self._paused_event.is_set():
                    continue

                # 100% on-device local wake-word gatekeeper when in standby (NOT in active follow-up):
                # drops background human room chatter locally with ZERO cloud STT calls!
                if self._gate.enabled and not self._gate.in_followup_window and local_wake.active:
                    woke, _local_txt, verified_locally = local_wake.verify_wake_phrase(
                        wav_bytes,
                        wake_phrase=self._gate.wake_phrase,
                    )
                    if verified_locally and not woke:
                        continue

                stt_key = (
                    self.engine.settings.stt_provider,
                    self.engine.settings.groq_api_key,
                    self.engine.settings.gemini_api_key,
                )
                if cached_stt is None or cached_stt_key != stt_key:
                    cached_stt = build_stt_provider(self.engine.settings)
                    cached_stt_key = stt_key

                transcript = cached_stt.transcribe(  # type: ignore[attr-defined]
                    wav_bytes, language=self.engine.settings.stt_language
                )
                if not transcript:
                    continue

                triggered, command = self._gate.filter_transcript(transcript)
                if not triggered:
                    continue

                if not command:
                    self.wake_ping.emit()
                    continue

                # Pause listener immediately while NOVA thinks & speaks back
                self._paused_event.set()
                self.command_heard.emit(command)
            except Exception:  # noqa: BLE001
                time.sleep(0.5)


class _AutoSizeMarkdownView(QTextBrowser):
    """Borderless rich-Markdown QTextBrowser that automatically fits its exact content height."""

    def __init__(self, markdown_text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setOpenExternalLinks(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setStyleSheet("QTextBrowser { background: transparent; border: none; padding: 0px; }")
        self.document().setDocumentMargin(2)
        self.setHtml(markdown_to_qt_html(markdown_text))
        self.document().contentsChanged.connect(self._sync_height)
        QTimer.singleShot(0, self._sync_height)

    def _sync_height(self) -> None:
        width = max(self.viewport().width(), 420)
        self.document().setTextWidth(width)
        doc_h = int(self.document().size().height()) + 8
        self.setFixedHeight(max(doc_h, 28))

    def resizeEvent(self, event: object) -> None:
        super().resizeEvent(event)  # type: ignore[arg-type]
        self._sync_height()


class NovaDesktopApp(QMainWindow):
    """Full native Windows desktop application for NOVA with collapsible Mini-HUD."""

    _playback_audio_level = Signal(float)

    def __init__(
        self,
        engine: NovaEngine,
        *,
        enable_background_listeners: bool | None = None,
    ) -> None:
        super().__init__()
        self.engine = engine
        self.player = BargeInAudioPlayer(
            output_device_query=engine.settings.audio_output_device,
            on_audio_level=self._playback_audio_level.emit,
        )
        self._speak_responses = True
        self._tts_provider: object | None = None
        self._last_turn_was_voice = False
        self._agent_worker: _AgentWorker | None = None
        self._voice_worker: _VoiceCaptureWorker | None = None
        self._handsfree_worker: _HandsFreeWakeWorker | None = None
        self._chat_blocks: list[str] = []
        self._force_quit = False
        self._hotkey_was_down = False
        self._global_hotkey: GlobalHotkey | None = None

        is_offscreen = os.environ.get("QT_QPA_PLATFORM", "").lower() == "offscreen"
        self._allow_bg = (
            (not is_offscreen)
            if enable_background_listeners is None
            else enable_background_listeners
        )
        self._handsfree_enabled = bool(engine.settings.handsfree_enabled and self._allow_bg)
        self._show_floating_orb = bool(engine.settings.show_floating_orb)

        # Collapsible always-on-top Mini-HUD sharing the same engine & audio player
        self.mini_hud = NovaFloatingHUD(
            self.engine,
            on_expand_to_app=self.show_full_window,
            on_hide=self._sync_floating_orb_visibility,
            manage_tray=False,
            player=self.player,
        )

        # Always-on-top Ambient Listening Pill shown when the main app is closed to tray
        self.status_orb = NovaStatusOrbOverlay(
            on_open_hud=self.switch_to_mini_hud,
            on_open_app=self.show_full_window,
            on_toggle_handsfree=self._toggle_handsfree,
            on_hide_orb=self._disable_floating_orb,
            on_barge_in=self._barge_in_stop,
        )
        self._playback_audio_level.connect(self.status_orb.set_audio_level)

        self._setup_window()
        self._build_ui()
        self._setup_tray()
        self._refresh_memory_view()
        self._refresh_activity_view()
        if self._allow_bg:
            self._setup_global_hotkey()
            if self._handsfree_enabled:
                self._start_handsfree_listener()
        self._check_first_run_onboarding()

    def _setup_window(self) -> None:
        self.setWindowTitle("NOVA")
        self.setWindowIcon(build_app_qicon("#22d3ee"))
        self.resize(1120, 740)
        self.setMinimumSize(880, 580)
        self.setStyleSheet(_APP_STYLESHEET)
        _enable_windows_dark_titlebar(self)

    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("rootWidget")
        self.setCentralWidget(root)

        outer = QHBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # ---- Left Sidebar ----
        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(232)
        side_layout = QVBoxLayout(sidebar)
        side_layout.setContentsMargins(16, 22, 16, 18)
        side_layout.setSpacing(4)

        brand_row = QHBoxLayout()
        brand_row.setSpacing(10)
        self.orb_widget = GlowingOrbWidget(size=28)
        brand_col = QVBoxLayout()
        brand_col.setSpacing(0)
        title = QLabel("NOVA")
        title.setStyleSheet(
            "font-size: 16px; font-weight: 700; letter-spacing: 1.4px; color: #fafafa;"
        )
        self.status_lbl = QLabel("Ready")
        self.status_lbl.setStyleSheet("font-size: 11px; color: #71717a;")
        brand_col.addWidget(title)
        brand_col.addWidget(self.status_lbl)
        brand_row.addWidget(self.orb_widget)
        brand_row.addLayout(brand_col)
        brand_row.addStretch()
        side_layout.addLayout(brand_row)
        side_layout.addSpacing(22)

        section_lbl = QLabel("WORKSPACE")
        section_lbl.setStyleSheet(
            "font-size: 10px; font-weight: 600; letter-spacing: 1.2px; "
            "color: #52525b; padding-left: 10px; margin-bottom: 4px;"
        )
        side_layout.addWidget(section_lbl)

        self._nav_buttons: list[QPushButton] = []
        nav_items = [
            ("Assistant", 0),
            ("Memory", 1),
            ("Activity & Undo", 2),
            ("Settings", 3),
        ]
        for label, idx in nav_items:
            btn = QPushButton(label)
            btn.setObjectName("navBtn")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setProperty("active", idx == 0)
            btn.clicked.connect(lambda _checked=False, i=idx: self._switch_page(i))
            side_layout.addWidget(btn)
            self._nav_buttons.append(btn)

        side_layout.addStretch()

        self.provider_badge = QLabel("")
        self.provider_badge.setWordWrap(True)
        self.provider_badge.setStyleSheet(
            "background-color: #13151c; border: 1px solid #1e212d; "
            "border-radius: 10px; padding: 10px 12px; font-size: 11px; "
            "color: #71717a; line-height: 1.4;"
        )
        self._update_provider_badge()
        side_layout.addWidget(self.provider_badge)
        side_layout.addSpacing(8)

        self.handsfree_btn = QPushButton("")
        self.handsfree_btn.setObjectName("ghostBtn")
        self.handsfree_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.handsfree_btn.setToolTip(
            "Always-on background wake-word listening (works even when minimized to tray)"
        )
        self.handsfree_btn.clicked.connect(self._toggle_handsfree)
        self._sync_handsfree_labels()
        side_layout.addWidget(self.handsfree_btn)

        hud_btn = QPushButton("Switch to Mini-HUD")
        hud_btn.setObjectName("ghostBtn")
        hud_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        hud_btn.setToolTip("Collapse into the floating always-on-top command pill (Ctrl+Space)")
        hud_btn.clicked.connect(self.switch_to_mini_hud)
        side_layout.addWidget(hud_btn)

        outer.addWidget(sidebar)

        # ---- Main Stacked Pages ----
        self.pages = QStackedWidget()
        self.pages.addWidget(self._build_chat_page())
        self.pages.addWidget(self._build_memory_page())
        self.pages.addWidget(self._build_activity_page())
        self.pages.addWidget(self._build_settings_page())
        outer.addWidget(self.pages, stretch=1)

    # ------------------------------------------------------------------
    # Page 0: Assistant (Welcome State + Conversation + Floating Composer)
    # ------------------------------------------------------------------
    def _build_chat_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(36, 20, 36, 24)
        layout.setSpacing(14)

        # Minimal top bar
        top_bar = QHBoxLayout()
        hdr_sub = QLabel("36 tools · Safety Gate active")
        hdr_sub.setStyleSheet("font-size: 12px; color: #71717a;")

        self.tts_btn = QPushButton("Voice: On")
        self.tts_btn.setObjectName("ghostBtn")
        self.tts_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.tts_btn.clicked.connect(self._toggle_tts)

        clear_btn = QPushButton("New Chat")
        clear_btn.setObjectName("ghostBtn")
        clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        clear_btn.clicked.connect(self._clear_chat)

        top_bar.addWidget(hdr_sub)
        top_bar.addStretch()
        top_bar.addWidget(self.tts_btn)
        top_bar.addWidget(clear_btn)
        layout.addLayout(top_bar)

        # Welcome Hero vs Active Chat Stack
        self.chat_stack = QStackedWidget()

        # Index 0: Clean centered Welcome Hero
        welcome = QWidget()
        w_layout = QVBoxLayout(welcome)
        w_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        w_layout.setSpacing(16)

        hero_orb_row = QHBoxLayout()
        hero_orb_row.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hero_orb = GlowingOrbWidget(size=54)
        hero_orb_row.addWidget(self.hero_orb)
        w_layout.addLayout(hero_orb_row)

        greet = QLabel(f"{_greeting_text()}. What should we work on?")
        greet.setAlignment(Qt.AlignmentFlag.AlignCenter)
        greet.setStyleSheet("font-size: 24px; font-weight: 600; color: #fafafa;")
        w_layout.addWidget(greet)

        sub = QLabel("Speak or type an objective — NOVA can inspect your screen, control apps, browse, and remember context.")
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub.setWordWrap(True)
        sub.setStyleSheet("font-size: 13px; color: #71717a; max-width: 520px;")
        w_layout.addWidget(sub)
        w_layout.addSpacing(10)

        cards_grid = QGridLayout()
        cards_grid.setSpacing(10)
        starter_prompts = [
            ("Inspect my screen", "Look at my screen and summarize what is open."),
            ("Open windows", "What windows do I have open right now?"),
            ("System health", "Check my battery, CPU, and RAM usage."),
            ("Recall memory", "Search my memory and tell me what you remember about me."),
        ]
        for idx, (title_txt, prompt_txt) in enumerate(starter_prompts):
            card = QPushButton(f"{title_txt}\n{prompt_txt}")
            card.setObjectName("promptCard")
            card.setCursor(Qt.CursorShape.PointingHandCursor)
            card.setFixedWidth(290)
            card.clicked.connect(lambda _c=False, p=prompt_txt: self._run_objective(p))
            cards_grid.addWidget(card, idx // 2, idx % 2)

        grid_wrap = QHBoxLayout()
        grid_wrap.setAlignment(Qt.AlignmentFlag.AlignCenter)
        grid_wrap.addLayout(cards_grid)
        w_layout.addLayout(grid_wrap)

        self.chat_stack.addWidget(welcome)

        # Index 1: Active Chat Transcript (native rounded QFrame bubbles inside QScrollArea)
        self.chat_scroll = QScrollArea()
        self.chat_scroll.setWidgetResizable(True)
        self.chat_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.chat_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        self.chat_container = QWidget()
        self.chat_container.setStyleSheet("background: transparent;")
        self.chat_layout = QVBoxLayout(self.chat_container)
        self.chat_layout.setContentsMargins(6, 8, 12, 16)
        self.chat_layout.setSpacing(14)
        self.chat_layout.addStretch()

        self.chat_scroll.setWidget(self.chat_container)
        self.chat_stack.addWidget(self.chat_scroll)
        layout.addWidget(self.chat_stack, stretch=1)

        # Inline Permission Approval Banner
        self.approval_frame = QFrame()
        self.approval_frame.setStyleSheet(
            "background-color: #1f170a; border: 1px solid #d97706; border-radius: 12px;"
        )
        app_layout = QVBoxLayout(self.approval_frame)
        app_layout.setContentsMargins(16, 12, 16, 12)
        app_layout.setSpacing(8)
        self.approval_lbl = QLabel("")
        self.approval_lbl.setWordWrap(True)
        self.approval_lbl.setStyleSheet("color: #fde68a; font-size: 12px;")
        btn_row = QHBoxLayout()
        deny_btn = QPushButton("Deny")
        deny_btn.setStyleSheet("background-color: #7f1d1d; border-color: #ef4444; color: white;")
        deny_btn.clicked.connect(lambda: self._resolve_approval(False))
        approve_btn = QPushButton("Approve Action")
        approve_btn.setStyleSheet(
            "background-color: #15803d; border-color: #22c55e; color: white;"
        )
        approve_btn.clicked.connect(lambda: self._resolve_approval(True))
        btn_row.addStretch()
        btn_row.addWidget(deny_btn)
        btn_row.addWidget(approve_btn)
        app_layout.addWidget(self.approval_lbl)
        app_layout.addLayout(btn_row)
        self.approval_frame.hide()
        layout.addWidget(self.approval_frame)

        # Unified Floating Input Composer Pill
        composer = QFrame()
        composer.setObjectName("composerFrame")
        comp_layout = QHBoxLayout(composer)
        comp_layout.setContentsMargins(16, 8, 10, 8)
        comp_layout.setSpacing(8)

        self.input_box = QLineEdit()
        self.input_box.setObjectName("composerInput")
        self.input_box.setPlaceholderText("Ask NOVA anything...")
        self.input_box.returnPressed.connect(self._on_submit_text)

        self.mic_btn = QPushButton("Speak")
        self.mic_btn.setObjectName("micBtn")
        self.mic_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mic_btn.setFixedHeight(36)
        self.mic_btn.clicked.connect(self._on_mic_clicked)

        self.send_btn = QPushButton("↑")
        self.send_btn.setObjectName("sendCircleBtn")
        self.send_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.send_btn.setFixedSize(36, 36)
        self.send_btn.clicked.connect(self._on_submit_text)

        comp_layout.addWidget(self.input_box, stretch=1)
        comp_layout.addWidget(self.mic_btn)
        comp_layout.addWidget(self.send_btn)
        layout.addWidget(composer)

        return page

    # ------------------------------------------------------------------
    # Page 1: Memory Manager
    # ------------------------------------------------------------------
    def _build_memory_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(32, 24, 32, 24)
        layout.setSpacing(14)

        hdr = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title = QLabel("Memory")
        title.setStyleSheet("font-size: 20px; font-weight: 600; color: #fafafa;")
        sub = QLabel("Hybrid FTS5 + vector recall over durable facts and past episodes")
        sub.setStyleSheet("font-size: 12px; color: #71717a;")
        title_col.addWidget(title)
        title_col.addWidget(sub)

        self.mem_search_box = QLineEdit()
        self.mem_search_box.setPlaceholderText("Search memory...")
        self.mem_search_box.setFixedWidth(240)
        self.mem_search_box.returnPressed.connect(self._refresh_memory_view)
        search_btn = QPushButton("Search")
        search_btn.clicked.connect(self._refresh_memory_view)
        refresh_btn = QPushButton("Reset")
        refresh_btn.setObjectName("ghostBtn")
        refresh_btn.clicked.connect(self._clear_and_refresh_memory)
        hdr.addLayout(title_col)
        hdr.addStretch()
        hdr.addWidget(self.mem_search_box)
        hdr.addWidget(search_btn)
        hdr.addWidget(refresh_btn)
        layout.addLayout(hdr)

        add_card = QFrame()
        add_card.setStyleSheet(
            "QFrame { background-color: #11131a; border: 1px solid #1e212d; border-radius: 12px; }"
        )
        add_row = QHBoxLayout(add_card)
        add_row.setContentsMargins(12, 10, 12, 10)
        add_row.setSpacing(8)
        self.fact_topic_in = QLineEdit()
        self.fact_topic_in.setPlaceholderText("Topic (e.g. Browser)")
        self.fact_topic_in.setFixedWidth(155)
        self.fact_cat_in = QComboBox()
        self.fact_cat_in.addItems(["preference", "project", "general", "system"])
        self.fact_cat_in.setFixedWidth(115)
        self.fact_text_in = QLineEdit()
        self.fact_text_in.setPlaceholderText("Add a durable fact for NOVA to remember...")
        add_btn = QPushButton("Save Fact")
        add_btn.setObjectName("primaryBtn")
        add_btn.clicked.connect(self._add_memory_fact)
        del_btn = QPushButton("Delete Selected")
        del_btn.setObjectName("ghostBtn")
        del_btn.clicked.connect(self._delete_selected_fact)
        add_row.addWidget(self.fact_topic_in)
        add_row.addWidget(self.fact_cat_in)
        add_row.addWidget(self.fact_text_in, stretch=1)
        add_row.addWidget(add_btn)
        add_row.addWidget(del_btn)
        layout.addWidget(add_card)

        facts_lbl = QLabel("SEMANTIC FACTS")
        facts_lbl.setStyleSheet(
            "font-size: 11px; font-weight: 600; letter-spacing: 1px; color: #71717a;"
        )
        layout.addWidget(facts_lbl)

        self.facts_table = QTableWidget(0, 4)
        self.facts_table.setHorizontalHeaderLabels(["ID", "Category", "Topic", "Fact"])
        self._style_table(self.facts_table, stretch_col=3)
        self.facts_table.setColumnWidth(0, 52)
        self.facts_table.setColumnWidth(1, 100)
        self.facts_table.setColumnWidth(2, 150)
        layout.addWidget(self.facts_table, stretch=1)

        ep_lbl = QLabel("RECENT EPISODES")
        ep_lbl.setStyleSheet(
            "font-size: 11px; font-weight: 600; letter-spacing: 1px; color: #71717a;"
        )
        layout.addWidget(ep_lbl)

        self.episodes_table = QTableWidget(0, 4)
        self.episodes_table.setHorizontalHeaderLabels(["Time", "Objective", "Tools", "Outcome"])
        self._style_table(self.episodes_table, stretch_col=3)
        self.episodes_table.setColumnWidth(0, 145)
        self.episodes_table.setColumnWidth(1, 220)
        self.episodes_table.setColumnWidth(2, 150)
        layout.addWidget(self.episodes_table, stretch=1)

        return page

    # ------------------------------------------------------------------
    # Page 2: Activity & Undo Journal
    # ------------------------------------------------------------------
    def _build_activity_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(32, 24, 32, 24)
        layout.setSpacing(14)

        hdr = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title = QLabel("Activity & Undo")
        title.setStyleSheet("font-size: 20px; font-weight: 600; color: #fafafa;")
        sub = QLabel("Every tool call is audited; reversible actions can be rolled back with one click")
        sub.setStyleSheet("font-size: 12px; color: #71717a;")
        title_col.addWidget(title)
        title_col.addWidget(sub)

        undo_latest_btn = QPushButton("Undo Latest")
        undo_latest_btn.setObjectName("primaryBtn")
        undo_latest_btn.clicked.connect(self._undo_latest)
        undo_sel_btn = QPushButton("Undo Selected")
        undo_sel_btn.clicked.connect(self._undo_selected)
        refresh_btn = QPushButton("Refresh")
        refresh_btn.setObjectName("ghostBtn")
        refresh_btn.clicked.connect(self._refresh_activity_view)
        hdr.addLayout(title_col)
        hdr.addStretch()
        hdr.addWidget(undo_sel_btn)
        hdr.addWidget(undo_latest_btn)
        hdr.addWidget(refresh_btn)
        layout.addLayout(hdr)

        # Live Diagnostics KPI Strip (8 observability metrics)
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(10)
        self._kpi_labels: dict[str, QLabel] = {}
        kpi_defs = [
            ("completion", "COMPLETION RATE"),
            ("latency", "AVG LATENCY"),
            ("safety", "FAIL / ESCALATION"),
            ("recovery", "RECOVERY RATE"),
            ("tokens", "TOKENS & EST. COST"),
        ]
        for key, heading in kpi_defs:
            card = QFrame()
            card.setStyleSheet(
                "QFrame { background-color: #11141d; border: 1px solid #1e2333; border-radius: 10px; }"
            )
            c_lay = QVBoxLayout(card)
            c_lay.setContentsMargins(12, 9, 12, 9)
            c_lay.setSpacing(2)
            h_lbl = QLabel(heading)
            h_lbl.setStyleSheet(
                "border: none; font-size: 9px; font-weight: 700; letter-spacing: 0.9px; color: #71717a;"
            )
            v_lbl = QLabel("—")
            v_lbl.setStyleSheet("border: none; font-size: 13px; font-weight: 600; color: #f4f4f5;")
            c_lay.addWidget(h_lbl)
            c_lay.addWidget(v_lbl)
            kpi_row.addWidget(card, stretch=1)
            self._kpi_labels[key] = v_lbl
        layout.addLayout(kpi_row)

        undo_lbl = QLabel("PENDING REVERSIBLE ACTIONS")
        undo_lbl.setStyleSheet(
            "font-size: 11px; font-weight: 600; letter-spacing: 1px; color: #71717a;"
        )
        layout.addWidget(undo_lbl)

        self.undo_table = QTableWidget(0, 4)
        self.undo_table.setHorizontalHeaderLabels(["Undo #", "Time", "Tool", "Summary"])
        self._style_table(self.undo_table, stretch_col=3)
        self.undo_table.setMaximumHeight(175)
        layout.addWidget(self.undo_table)

        audit_lbl = QLabel("AUDIT LOG")
        audit_lbl.setStyleSheet(
            "font-size: 11px; font-weight: 600; letter-spacing: 1px; color: #71717a;"
        )
        layout.addWidget(audit_lbl)

        self.audit_table = QTableWidget(0, 6)
        self.audit_table.setHorizontalHeaderLabels(
            ["Time", "Tool", "Risk", "Status", "Latency", "Summary"]
        )
        self._style_table(self.audit_table, stretch_col=5)
        self.audit_table.setColumnWidth(0, 145)
        self.audit_table.setColumnWidth(1, 155)
        self.audit_table.setColumnWidth(2, 105)
        self.audit_table.setColumnWidth(3, 95)
        self.audit_table.setColumnWidth(4, 72)
        layout.addWidget(self.audit_table, stretch=1)

        return page

    # ------------------------------------------------------------------
    # Page 3: Settings
    # ------------------------------------------------------------------
    def _build_settings_page(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        page = QWidget()
        page.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(32, 24, 32, 28)
        layout.setSpacing(16)

        title = QLabel("Settings & API Keys")
        title.setStyleSheet("font-size: 20px; font-weight: 600; color: #fafafa;")
        sub = QLabel(
            "Bring your own API keys (saved locally in .env, never shared) and configure voice & safety"
        )
        sub.setStyleSheet("font-size: 12px; color: #71717a;")
        layout.addWidget(title)
        layout.addWidget(sub)

        # First-run onboarding banner (hidden once at least one key or local mode is configured)
        self.onboarding_banner = QFrame()
        self.onboarding_banner.setMaximumWidth(720)
        self.onboarding_banner.setStyleSheet(
            "QFrame { background-color: rgba(14, 116, 144, 0.18); "
            "border: 1px solid #38bdf8; border-radius: 12px; }"
        )
        ob_layout = QVBoxLayout(self.onboarding_banner)
        ob_layout.setContentsMargins(16, 12, 16, 12)
        ob_lbl = QLabel(
            "Welcome to NOVA! Paste a free Gemini or Groq API key below "
            "(or switch Brain to 'local' for Ollama), then click Save & Apply Settings."
        )
        ob_lbl.setWordWrap(True)
        ob_lbl.setStyleSheet("border: none; color: #bae6fd; font-size: 13px; font-weight: 500;")
        ob_layout.addWidget(ob_lbl)
        self.onboarding_banner.hide()
        layout.addWidget(self.onboarding_banner)

        # ---- API Keys Card (BYOK) ----
        keys_card = QFrame()
        keys_card.setObjectName("keysCard")
        keys_card.setStyleSheet(
            "QFrame#keysCard { background-color: #11131a; border: 1px solid #1e212d; border-radius: 14px; }"
        )
        keys_card.setMaximumWidth(720)
        keys_form = QFormLayout(keys_card)
        keys_form.setContentsMargins(24, 20, 24, 20)
        keys_form.setSpacing(14)

        self.gemini_key_in = QLineEdit()
        self.gemini_key_in.setEchoMode(QLineEdit.EchoMode.Password)
        self.gemini_key_in.setPlaceholderText(
            "Configured (enter new key to replace)"
            if self.engine.settings.has_gemini_key
            else "Paste Gemini API key (free at aistudio.google.com/apikey)"
        )

        self.groq_key_in = QLineEdit()
        self.groq_key_in.setEchoMode(QLineEdit.EchoMode.Password)
        self.groq_key_in.setPlaceholderText(
            "Configured (enter new key to replace)"
            if self.engine.settings.has_groq_key
            else "Paste Groq API key (free at console.groq.com/keys)"
        )

        key_tools_row = QHBoxLayout()
        self.show_keys_btn = QPushButton("Show Keys")
        self.show_keys_btn.setObjectName("ghostBtn")
        self.show_keys_btn.setCheckable(True)
        self.show_keys_btn.toggled.connect(self._toggle_api_key_visibility)
        links_lbl = QLabel(
            '<a href="https://aistudio.google.com/apikey" style="color:#38bdf8; text-decoration:none;">Get Gemini Key</a>'
            '  ·  '
            '<a href="https://console.groq.com/keys" style="color:#38bdf8; text-decoration:none;">Get Groq Key</a>'
        )
        links_lbl.setOpenExternalLinks(True)
        links_lbl.setStyleSheet("font-size: 12px;")
        key_tools_row.addWidget(self.show_keys_btn)
        key_tools_row.addSpacing(12)
        key_tools_row.addWidget(links_lbl)
        key_tools_row.addStretch()

        keys_form.addRow("Gemini API Key", self.gemini_key_in)
        keys_form.addRow("Groq API Key", self.groq_key_in)
        keys_form.addRow("", key_tools_row)
        layout.addWidget(keys_card)

        # ---- Providers, Audio & Behavior Card ----
        card = QFrame()
        card.setObjectName("settingsCard")
        card.setStyleSheet(
            "QFrame#settingsCard { background-color: #11131a; border: 1px solid #1e212d; border-radius: 14px; }"
        )
        card.setMaximumWidth(720)
        form = QFormLayout(card)
        form.setContentsMargins(24, 22, 24, 22)
        form.setSpacing(15)

        self.llm_combo = QComboBox()
        self.llm_combo.addItems(["auto", "gemini", "groq", "local"])
        self.llm_combo.setCurrentText(self.engine.settings.provider)

        self.local_llm_in = QLineEdit()
        self.local_llm_in.setPlaceholderText("qwen2.5:3b (Ollama local fallback model)")
        self.local_llm_in.setText(self.engine.settings.local_llm_model)

        self.stt_combo = QComboBox()
        self.stt_combo.addItems(["auto", "groq", "gemini", "local"])
        self.stt_combo.setCurrentText(self.engine.settings.stt_provider)

        self.tts_combo = QComboBox()
        self.tts_combo.addItems(["auto", "groq", "gemini", "local"])
        self.tts_combo.setCurrentText(self.engine.settings.tts_provider)

        self.speaker_combo = QComboBox()
        self.speaker_combo.setEditable(True)
        self.speaker_combo.addItem("System Default", "")
        for spk in _list_windows_speakers():
            self.speaker_combo.addItem(spk, spk)
        if self.engine.settings.audio_output_device:
            self.speaker_combo.setCurrentText(self.engine.settings.audio_output_device)

        self.wake_word_in = QLineEdit()
        self.wake_word_in.setPlaceholderText("hey nova (leave blank for open hands-free)")
        self.wake_word_in.setText(self.engine.settings.wake_word)

        self.followup_sec_in = QLineEdit()
        self.followup_sec_in.setPlaceholderText("8 (seconds; set 0 for strict wake-word only)")
        self.followup_sec_in.setText(str(int(self.engine.settings.conversation_timeout_seconds)))

        self.handsfree_chk = QCheckBox(
            "Enable always-on Hands-Free wake word (works while minimized in tray)"
        )
        self.handsfree_chk.setChecked(self.engine.settings.handsfree_enabled)
        self.handsfree_chk.setStyleSheet("color: #d4d4d8; font-size: 13px;")

        self.barge_in_chk = QCheckBox(
            "Interruptive voice barge-in (speak over NOVA to interrupt & keep talking naturally)"
        )
        self.barge_in_chk.setChecked(self.engine.settings.voice_barge_in)
        self.barge_in_chk.setStyleSheet("color: #d4d4d8; font-size: 13px;")

        self.startup_chk = QCheckBox(
            "Launch NOVA silently in the background when Windows starts"
        )
        self.startup_chk.setChecked(is_windows_startup_enabled())
        self.startup_chk.setStyleSheet("color: #d4d4d8; font-size: 13px;")

        self.orb_chk = QCheckBox(
            "Show floating Status Orb on screen when NOVA is closed to tray"
        )
        self.orb_chk.setChecked(self._show_floating_orb)
        self.orb_chk.setStyleSheet("color: #d4d4d8; font-size: 13px;")

        self.auto_rev_chk = QCheckBox("Auto-approve reversible actions (logged to Undo Journal)")
        self.auto_rev_chk.setChecked(self.engine.settings.auto_approve_reversible)
        self.auto_rev_chk.setStyleSheet("color: #d4d4d8; font-size: 13px;")

        form.addRow("Brain (LLM) Provider", self.llm_combo)
        form.addRow("Local Ollama Model", self.local_llm_in)
        form.addRow("Ears (STT) Provider", self.stt_combo)
        form.addRow("Voice (TTS) Provider", self.tts_combo)
        form.addRow("Output Speaker", self.speaker_combo)
        form.addRow("Wake Phrase", self.wake_word_in)
        form.addRow("Follow-Up Window (s)", self.followup_sec_in)
        form.addRow("Hands-Free", self.handsfree_chk)
        form.addRow("Voice Barge-In", self.barge_in_chk)
        form.addRow("Floating Orb", self.orb_chk)
        form.addRow("Windows Startup", self.startup_chk)
        form.addRow("Safety", self.auto_rev_chk)
        layout.addWidget(card)

        btn_row = QHBoxLayout()
        btn_row.setMaximumWidth(680) if hasattr(btn_row, "setMaximumWidth") else None
        self.settings_status_lbl = QLabel("")
        self.settings_status_lbl.setStyleSheet("color: #34d399; font-size: 12px;")
        save_btn = QPushButton("Save & Apply Settings")
        save_btn.setObjectName("primaryBtn")
        save_btn.clicked.connect(self._save_settings)
        btn_row.addWidget(save_btn)
        btn_row.addWidget(self.settings_status_lbl)
        btn_row.addStretch()
        layout.addLayout(btn_row)

        layout.addStretch()
        scroll.setWidget(page)
        return scroll

    def _toggle_api_key_visibility(self, checked: bool) -> None:
        mode = QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
        self.gemini_key_in.setEchoMode(mode)
        self.groq_key_in.setEchoMode(mode)
        self.show_keys_btn.setText("Hide Keys" if checked else "Show Keys")

    def _check_first_run_onboarding(self) -> None:
        s = self.engine.settings
        needs_keys = not s.has_gemini_key and not s.has_groq_key and s.provider != "local"
        if needs_keys:
            self.onboarding_banner.show()
            self._switch_page(3)
        else:
            self.onboarding_banner.hide()

    @staticmethod
    def _style_table(table: QTableWidget, *, stretch_col: int) -> None:
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setAlternatingRowColors(True)
        table.setShowGrid(False)
        table.verticalHeader().setVisible(False)
        table.verticalHeader().setDefaultSectionSize(36)
        table.horizontalHeader().setSectionResizeMode(
            stretch_col, QHeaderView.ResizeMode.Stretch
        )

    # ------------------------------------------------------------------
    # System Tray & Window Switching
    # ------------------------------------------------------------------
    def _setup_tray(self) -> None:
        self.tray = QSystemTrayIcon(build_app_qicon("#22d3ee"), self)
        self.tray.setToolTip("NOVA — Personal AI Computer Agent")
        menu = QMenu()

        open_act = QAction("Open NOVA Desktop App", self)
        open_act.triggered.connect(self.show_full_window)

        hud_act = QAction("Toggle Floating Mini-HUD (Ctrl+Space)", self)
        hud_act.triggered.connect(self._toggle_mini_hud)

        self.tray_handsfree_act = QAction("Hands-Free ('Hey NOVA')", self)
        self.tray_handsfree_act.setCheckable(True)
        self.tray_handsfree_act.setChecked(self._handsfree_enabled)
        self.tray_handsfree_act.triggered.connect(self._toggle_handsfree)

        self.tray_orb_act = QAction("Show Floating Status Orb", self)
        self.tray_orb_act.setCheckable(True)
        self.tray_orb_act.setChecked(self._show_floating_orb)
        self.tray_orb_act.triggered.connect(self._toggle_floating_orb)

        undo_act = QAction("Undo Last Reversible Action", self)
        undo_act.triggered.connect(self._undo_latest)

        quit_act = QAction("Quit NOVA", self)
        quit_act.triggered.connect(self._quit_completely)

        menu.addAction(open_act)
        menu.addAction(hud_act)
        menu.addAction(self.tray_handsfree_act)
        menu.addAction(self.tray_orb_act)
        menu.addAction(undo_act)
        menu.addSeparator()
        menu.addAction(quit_act)

        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in {
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        }:
            if self.isVisible():
                self.hide()
            else:
                self.show_full_window()

    def show_full_window(self) -> None:
        self.mini_hud.hide()
        self.status_orb.hide()
        self.showNormal()
        self.raise_()
        self.activateWindow()
        self.input_box.setFocus()

    def switch_to_mini_hud(self) -> None:
        self.hide()
        self.status_orb.hide()
        self.mini_hud.show()
        self.mini_hud.raise_()
        self.mini_hud.activateWindow()
        self.mini_hud.input_box.setFocus()

    def _toggle_mini_hud(self) -> None:
        if self.mini_hud.isVisible():
            self.mini_hud.hide()
            self._sync_floating_orb_visibility()
        else:
            self.switch_to_mini_hud()

    def _sync_floating_orb_visibility(self) -> None:
        """Show the floating Status Orb whenever NOVA is running in tray (no window open)."""
        should_show = (
            self._show_floating_orb
            and not self.isVisible()
            and not self.mini_hud.isVisible()
        )
        if should_show:
            self.status_orb.show()
            self.status_orb.raise_()
        else:
            self.status_orb.hide()

    def _toggle_floating_orb(self) -> None:
        self._show_floating_orb = not self._show_floating_orb
        self.engine.settings.show_floating_orb = self._show_floating_orb
        self.tray_orb_act.setChecked(self._show_floating_orb)
        if hasattr(self, "orb_chk"):
            self.orb_chk.setChecked(self._show_floating_orb)
        self._sync_floating_orb_visibility()

    def _disable_floating_orb(self) -> None:
        self._show_floating_orb = False
        self.engine.settings.show_floating_orb = False
        self.tray_orb_act.setChecked(False)
        if hasattr(self, "orb_chk"):
            self.orb_chk.setChecked(False)
        self.status_orb.hide()

    def _barge_in_stop(self) -> None:
        if self._agent_worker is not None and self._agent_worker.isRunning():
            self._agent_worker.cancel()
        self.player.stop()
        self._set_state("idle", "Ready")

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._force_quit:
            event.accept()
            return
        event.ignore()
        self.hide()
        self._sync_floating_orb_visibility()
        if self.tray.isVisible():
            self.tray.showMessage(
                "NOVA is running in the tray",
                "Say 'Hey NOVA' anytime or click the floating orb.",
                QSystemTrayIcon.MessageIcon.Information,
                2200,
            )

    def _quit_completely(self) -> None:
        self._force_quit = True
        self._stop_handsfree_listener()
        self.player.stop()
        self.mini_hud.hide()
        self.status_orb.hide()
        self.tray.hide()
        self.close()
        QApplication.quit()

    # ------------------------------------------------------------------
    # Background Always-On Hands-Free Wake Word & Global Hotkey
    # ------------------------------------------------------------------
    def _setup_global_hotkey(self) -> None:
        try:
            self._global_hotkey = GlobalHotkey(self.engine.settings.ptt_hotkey)
        except ValueError:
            self._global_hotkey = GlobalHotkey("ctrl+space")
        self._hotkey_timer = QTimer(self)
        self._hotkey_timer.setInterval(85)
        self._hotkey_timer.timeout.connect(self._poll_global_hotkey)
        self._hotkey_timer.start()

    def _poll_global_hotkey(self) -> None:
        if self._global_hotkey is None:
            return
        pressed = self._global_hotkey.is_pressed()
        if pressed and not self._hotkey_was_down:
            self._hotkey_was_down = True
            # If NOVA is actively speaking, Ctrl+Space acts as instant barge-in!
            if self.player.is_playing:
                self._barge_in_stop()
            else:
                self._toggle_mini_hud()
        elif not pressed:
            self._hotkey_was_down = False

    def _sync_handsfree_labels(self) -> None:
        wake = self.engine.settings.wake_word.strip() or "Open"
        if self._handsfree_enabled:
            self.handsfree_btn.setText(f"Hands-Free: On ({wake})")
            self.handsfree_btn.setStyleSheet(
                "background-color: rgba(34, 211, 238, 0.12); "
                "border: 1px solid rgba(56, 189, 248, 0.55); color: #38bdf8;"
            )
        else:
            self.handsfree_btn.setText("Hands-Free: Off")
            self.handsfree_btn.setStyleSheet("")
        if hasattr(self, "tray_handsfree_act"):
            self.tray_handsfree_act.setChecked(self._handsfree_enabled)

    def _start_handsfree_listener(self) -> None:
        if self._handsfree_worker is not None and self._handsfree_worker.isRunning():
            self._handsfree_worker.set_paused(False)
            return
        self._handsfree_worker = _HandsFreeWakeWorker(self.engine)
        self._handsfree_worker.command_heard.connect(self._on_handsfree_command)
        self._handsfree_worker.wake_ping.connect(self._on_wake_ping)
        self._handsfree_worker.status_changed.connect(self._set_state)
        self._handsfree_worker.audio_level.connect(self.status_orb.set_audio_level)
        self._handsfree_worker.start()

    def _stop_handsfree_listener(self) -> None:
        if self._handsfree_worker is not None:
            self._handsfree_worker.request_stop()
            self._handsfree_worker.wait(1200)
            self._handsfree_worker = None

    def _set_handsfree_paused(self, paused: bool) -> None:
        if self._handsfree_worker is not None:
            self._handsfree_worker.set_paused(paused)

    def _toggle_handsfree(self) -> None:
        self._handsfree_enabled = not self._handsfree_enabled
        self.engine.settings.handsfree_enabled = self._handsfree_enabled
        if self._handsfree_enabled:
            self._start_handsfree_listener()
        else:
            self._stop_handsfree_listener()
            self._set_state("idle", "Ready")
        self._sync_handsfree_labels()
        if hasattr(self, "handsfree_chk"):
            self.handsfree_chk.setChecked(self._handsfree_enabled)

    def _on_wake_ping(self) -> None:
        self._set_state("listening", "Yes? I'm listening...")
        if not self.isVisible() and not self.mini_hud.isVisible():
            self.mini_hud.show()
            self.mini_hud.raise_()

    def _on_handsfree_command(self, command: str) -> None:
        self._run_objective(command, from_voice=True)

    # ------------------------------------------------------------------
    # Navigation & Status
    # ------------------------------------------------------------------
    def _switch_page(self, index: int) -> None:
        self.pages.setCurrentIndex(index)
        for idx, btn in enumerate(self._nav_buttons):
            btn.setProperty("active", idx == index)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        if index == 1:
            self._refresh_memory_view()
        elif index == 2:
            self._refresh_activity_view()

    def _set_state(self, state: str, label: str) -> None:
        self.orb_widget.set_state(state)
        self.hero_orb.set_state(state)
        self.status_lbl.setText(label)
        self.status_orb.set_status(state, label)

    def _update_provider_badge(self) -> None:
        s = self.engine.settings
        spk = s.audio_output_device or "System Default"
        self.provider_badge.setText(
            f"Brain  {s.provider}\nVoice  {s.stt_provider} / {s.tts_provider}\nAudio  {spk[:22]}"
        )

    # ------------------------------------------------------------------
    # Chat & Voice Execution
    # ------------------------------------------------------------------
    def _append_chat_block(self, sender: str, text: str, *, meta: str = "") -> None:
        self.chat_stack.setCurrentIndex(1)
        row = QWidget()
        row.setStyleSheet("background: transparent;")
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)

        if sender == "user":
            bubble = QFrame()
            bubble.setObjectName("userBubble")
            bubble.setStyleSheet(
                "QFrame#userBubble { background-color: #1c2230; border: 1px solid #2b3347; "
                "border-radius: 16px; }"
            )
            bubble.setMaximumWidth(580)
            b_layout = QVBoxLayout(bubble)
            b_layout.setContentsMargins(16, 11, 16, 11)
            lbl = QLabel(text)
            lbl.setWordWrap(True)
            lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            lbl.setStyleSheet("border: none; color: #fafafa; font-size: 14px; line-height: 1.5;")
            b_layout.addWidget(lbl)
            row_layout.addStretch()
            row_layout.addWidget(bubble)
        elif sender == "nova":
            card = QFrame()
            card.setObjectName("novaBubble")
            card.setStyleSheet(
                "QFrame#novaBubble { background-color: #11141d; border: 1px solid #1f2433; "
                "border-radius: 16px; }"
            )
            card.setMaximumWidth(780)
            c_layout = QVBoxLayout(card)
            c_layout.setContentsMargins(20, 15, 20, 15)
            c_layout.setSpacing(8)

            hdr = QHBoxLayout()
            hdr.setSpacing(8)
            dot = GlowingOrbWidget(size=14)
            name = QLabel("NOVA")
            name.setStyleSheet(
                "border: none; font-size: 11px; font-weight: 700; "
                "letter-spacing: 1px; color: #38bdf8;"
            )
            copy_btn = QPushButton("Copy")
            copy_btn.setObjectName("ghostBtn")
            copy_btn.setFixedHeight(24)
            copy_btn.setStyleSheet(
                "QPushButton { background: transparent; border: 1px solid #222738; "
                "color: #71717a; border-radius: 6px; padding: 2px 8px; font-size: 10px; }"
                "QPushButton:hover { color: #f4f4f5; border-color: #38bdf8; }"
            )
            copy_btn.clicked.connect(
                lambda _c=False, t=text, b=copy_btn: self._copy_reply_text(t, b)
            )
            hdr.addWidget(dot)
            hdr.addWidget(name)
            hdr.addStretch()
            hdr.addWidget(copy_btn)
            c_layout.addLayout(hdr)

            if meta:
                meta_lbl = QLabel(meta)
                meta_lbl.setWordWrap(True)
                meta_lbl.setStyleSheet(
                    "background-color: #161a26; border: 1px solid #232a3d; "
                    "border-radius: 8px; padding: 5px 10px; color: #7dd3fc; font-size: 11px;"
                )
                c_layout.addWidget(meta_lbl)

            body = _AutoSizeMarkdownView(text)
            c_layout.addWidget(body)

            row_layout.addWidget(card)
            row_layout.addStretch()
        else:
            sys_lbl = QLabel(text)
            sys_lbl.setWordWrap(True)
            sys_lbl.setStyleSheet("color: #fbbf24; font-size: 12px; padding: 2px 6px;")
            row_layout.addWidget(sys_lbl)
            row_layout.addStretch()

        # Insert above the trailing stretch spacer
        self.chat_layout.insertWidget(self.chat_layout.count() - 1, row)
        self._chat_blocks.append(text)
        QTimer.singleShot(
            30,
            lambda: self.chat_scroll.verticalScrollBar().setValue(
                self.chat_scroll.verticalScrollBar().maximum()
            ),
        )

    @staticmethod
    def _copy_reply_text(text: str, button: QPushButton) -> None:
        QApplication.clipboard().setText(text)
        button.setText("Copied")
        QTimer.singleShot(1400, lambda: button.setText("Copy"))

    def _clear_chat(self) -> None:
        self.engine.reset_conversation()
        self._chat_blocks.clear()
        while self.chat_layout.count() > 1:
            item = self.chat_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self.chat_stack.setCurrentIndex(0)

    def _toggle_tts(self) -> None:
        self._speak_responses = not self._speak_responses
        self.tts_btn.setText("Voice: On" if self._speak_responses else "Voice: Off")
        if not self._speak_responses:
            self.player.stop()

    def _on_submit_text(self) -> None:
        text = self.input_box.text().strip()
        if not text:
            return
        self.input_box.clear()
        self._run_objective(text)

    def _on_mic_clicked(self) -> None:
        if self._voice_worker is not None and self._voice_worker.isRunning():
            self._voice_worker.request_stop()
            return
        self._set_handsfree_paused(True)
        self.player.stop()
        self._set_state("listening", "Listening...")
        self.mic_btn.setText("Stop")
        self.mic_btn.setProperty("recording", True)
        self.mic_btn.style().unpolish(self.mic_btn)
        self.mic_btn.style().polish(self.mic_btn)
        self._voice_worker = _VoiceCaptureWorker(self.engine)
        self._voice_worker.transcript_ready.connect(self._on_voice_transcript)
        self._voice_worker.error_occurred.connect(self._on_voice_error)
        self._voice_worker.start()

    def _reset_mic_btn(self) -> None:
        self.mic_btn.setText("Speak")
        self.mic_btn.setProperty("recording", False)
        self.mic_btn.style().unpolish(self.mic_btn)
        self.mic_btn.style().polish(self.mic_btn)

    def _on_voice_transcript(self, text: str) -> None:
        self._reset_mic_btn()
        self._run_objective(text, from_voice=True)

    def _on_voice_error(self, err: str) -> None:
        self._reset_mic_btn()
        self._set_state("idle", "Ready")
        self._append_chat_block("system", err)
        self._set_handsfree_paused(False)

    def _get_cached_tts(self) -> object:
        if self._tts_provider is None:
            from nova.voice.tts import build_tts_provider

            self._tts_provider = build_tts_provider(self.engine.settings)
        return self._tts_provider

    def _run_objective(self, objective: str, *, from_voice: bool = False) -> None:
        self._last_turn_was_voice = from_voice
        self._set_handsfree_paused(True)
        if self._agent_worker is not None and self._agent_worker.isRunning():
            self._agent_worker.cancel()
            self._agent_worker.wait(800)
        self.player.stop()
        self.approval_frame.hide()
        self._append_chat_block("user", objective)
        barge_in_on = bool(
            self._allow_bg and self._handsfree_enabled and self.engine.settings.voice_barge_in
        )
        self._agent_worker = _AgentWorker(
            self.engine,
            objective=objective,
            speak_reply=self._speak_responses,
            enable_voice_barge_in=barge_in_on,
            player=self.player,
            tts_provider=self._get_cached_tts() if self._speak_responses else None,
        )
        self._agent_worker.status_changed.connect(self._set_state)
        self._agent_worker.finished_turn.connect(self._on_turn_finished)
        self._agent_worker.error_occurred.connect(self._on_agent_error)
        self._agent_worker.voice_barge_in.connect(self._on_voice_barge_in)
        self._agent_worker.finished.connect(self._on_agent_worker_done)
        self._agent_worker.start()

    def _resolve_approval(self, approved: bool) -> None:
        self._set_handsfree_paused(True)
        self.approval_frame.hide()
        barge_in_on = bool(
            self._allow_bg and self._handsfree_enabled and self.engine.settings.voice_barge_in
        )
        self._agent_worker = _AgentWorker(
            self.engine,
            approval_decision=approved,
            speak_reply=self._speak_responses,
            enable_voice_barge_in=barge_in_on,
            player=self.player,
            tts_provider=self._get_cached_tts() if self._speak_responses else None,
        )
        self._agent_worker.status_changed.connect(self._set_state)
        self._agent_worker.finished_turn.connect(self._on_turn_finished)
        self._agent_worker.error_occurred.connect(self._on_agent_error)
        self._agent_worker.voice_barge_in.connect(self._on_voice_barge_in)
        self._agent_worker.finished.connect(self._on_agent_worker_done)
        self._agent_worker.start()

    def _on_voice_barge_in(self) -> None:
        """User spoke over NOVA: keep conversation window open and listen immediately."""
        if self._handsfree_worker is not None:
            self._handsfree_worker.extend_conversation_window()
        self._set_state("listening", "Listening...")

    def _on_agent_worker_done(self) -> None:
        # Only extend the follow-up window if this turn was initiated by voice (never typed chat),
        # and only when conversation_timeout_seconds > 0!
        if not self.approval_frame.isVisible():
            if (
                self._last_turn_was_voice
                and self._handsfree_worker is not None
                and self._handsfree_enabled
                and self.engine.settings.conversation_timeout_seconds > 0
            ):
                self._handsfree_worker.extend_conversation_window()
            self._set_handsfree_paused(False)

    def _on_turn_finished(self, res: EngineTurnResult) -> None:
        tool_badges = [
            f"{ev.tool_name}: {ev.summary}"
            + (f" (undo #{ev.undo_id})" if ev.undo_id else "")
            for ev in res.events
            if ev.kind in {"tool_result", "policy_blocked", "approval_denied"}
        ]
        if res.status == "awaiting_approval" and res.pending_approval is not None:
            p = res.pending_approval
            self._set_state("approval", "Approval required")
            self.approval_lbl.setText(
                f"Permission Required — {p.tool_name}\n"
                f"Arguments: {json.dumps(p.arguments, ensure_ascii=False)}"
            )
            self.approval_frame.show()
            # If triggered hands-free while hidden in tray, bring window up for authorization
            if not self.isVisible():
                self.show_full_window()
            return

        meta = "  ·  ".join(tool_badges)
        self._append_chat_block("nova", res.reply_text or "(Done)", meta=meta)
        self._refresh_memory_view()
        self._refresh_activity_view()

    def _on_agent_error(self, err: str) -> None:
        self._set_state("idle", "Error")
        short = "Rate limited" if "429" in err else "Models busy"
        self.status_orb.show_brief_notice(short, state="error", duration_ms=2600)
        self._append_chat_block("system", f"Error: {err}")

    # ------------------------------------------------------------------
    # Memory & Activity Actions
    # ------------------------------------------------------------------
    def _clear_and_refresh_memory(self) -> None:
        self.mem_search_box.clear()
        self._refresh_memory_view()

    def _refresh_memory_view(self) -> None:
        query = self.mem_search_box.text().strip()
        if query:
            hits = self.engine.hybrid_memory.search(query, limit=20)
            facts = hits["facts"]
            episodes = hits["episodes"]
        else:
            facts = self.engine.hybrid_memory.list_facts(limit=40)
            episodes = self.engine.hybrid_memory.list_recent_episodes(limit=25)

        self.facts_table.setRowCount(len(facts))
        for r, item in enumerate(facts):
            self.facts_table.setItem(r, 0, QTableWidgetItem(str(item["id"])))
            self.facts_table.setItem(r, 1, QTableWidgetItem(str(item["category"])))
            self.facts_table.setItem(r, 2, QTableWidgetItem(str(item["topic"])))
            self.facts_table.setItem(r, 3, QTableWidgetItem(str(item["fact"])))

        self.episodes_table.setRowCount(len(episodes))
        for r, ep in enumerate(episodes):
            tools = ", ".join(ep.get("tools_used", [])) or "chat"
            self.episodes_table.setItem(r, 0, QTableWidgetItem(str(ep["timestamp"])[:19]))
            self.episodes_table.setItem(r, 1, QTableWidgetItem(str(ep["user_objective"])))
            self.episodes_table.setItem(r, 2, QTableWidgetItem(tools))
            self.episodes_table.setItem(r, 3, QTableWidgetItem(str(ep["outcome_summary"])))

    def _add_memory_fact(self) -> None:
        topic = self.fact_topic_in.text().strip()
        fact = self.fact_text_in.text().strip()
        if not topic or not fact:
            return
        self.engine.hybrid_memory.save_fact(
            topic=topic,
            fact=fact,
            category=self.fact_cat_in.currentText(),
        )
        self.fact_topic_in.clear()
        self.fact_text_in.clear()
        self._refresh_memory_view()

    def _delete_selected_fact(self) -> None:
        row = self.facts_table.currentRow()
        if row < 0:
            return
        id_item = self.facts_table.item(row, 0)
        if id_item is None:
            return
        self.engine.hybrid_memory.delete_fact(int(id_item.text()))
        self._refresh_memory_view()

    def _refresh_activity_view(self) -> None:
        if hasattr(self, "_kpi_labels"):
            d = self.engine.audit.get_diagnostics_summary()
            self._kpi_labels["completion"].setText(
                f"{d['task_completion_rate']}% ({d['total_requests']} req)"
            )
            self._kpi_labels["latency"].setText(
                f"{d['avg_task_latency_ms']:.0f}ms / {d['avg_tool_latency_ms']:.0f}ms"
            )
            self._kpi_labels["safety"].setText(
                f"{d['failed_execution_rate']}% / {d['permission_escalation_rate']}%"
            )
            self._kpi_labels["recovery"].setText(f"{d['recovery_success_rate']}%")
            tot_tok = d["total_input_tokens"] + d["total_output_tokens"]
            self._kpi_labels["tokens"].setText(f"{tot_tok:,} tok (${d['estimated_cost_usd']:.4f})")

        pending = self.engine.undo.list_pending(limit=20)
        self.undo_table.setRowCount(len(pending))
        for r, u in enumerate(pending):
            self.undo_table.setItem(r, 0, QTableWidgetItem(str(u["id"])))
            self.undo_table.setItem(r, 1, QTableWidgetItem(str(u["timestamp"])[:19]))
            self.undo_table.setItem(r, 2, QTableWidgetItem(str(u["tool_name"])))
            self.undo_table.setItem(r, 3, QTableWidgetItem(str(u["summary"])))

        audits = self.engine.audit.list_recent(limit=50)
        self.audit_table.setRowCount(len(audits))
        for r, a in enumerate(audits):
            self.audit_table.setItem(r, 0, QTableWidgetItem(str(a["timestamp"])[:19]))
            self.audit_table.setItem(r, 1, QTableWidgetItem(str(a["tool_name"])))
            self.audit_table.setItem(r, 2, QTableWidgetItem(str(a["risk_tier"])))
            self.audit_table.setItem(r, 3, QTableWidgetItem(str(a["status"])))
            self.audit_table.setItem(r, 4, QTableWidgetItem(f"{a['duration_ms']} ms"))
            self.audit_table.setItem(r, 5, QTableWidgetItem(str(a["result_summary"])))

    def _undo_latest(self) -> None:
        try:
            res = self.engine.undo.undo_latest()
            self._append_chat_block("system", f"Undo #{res['undo_id']}: {res['rollback_result']}")
            self._refresh_activity_view()
        except (ValueError, OSError) as exc:
            QMessageBox.information(self, "NOVA Undo", str(exc))

    def _undo_selected(self) -> None:
        row = self.undo_table.currentRow()
        if row < 0:
            self._undo_latest()
            return
        id_item = self.undo_table.item(row, 0)
        if id_item is None:
            return
        try:
            res = self.engine.undo.undo_by_id(int(id_item.text()))
            self._append_chat_block("system", f"Undo #{res['undo_id']}: {res['rollback_result']}")
            self._refresh_activity_view()
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "NOVA Undo", str(exc))

    # ------------------------------------------------------------------
    # Settings Persistence
    # ------------------------------------------------------------------
    def _save_settings(self) -> None:
        llm_val = self.llm_combo.currentText()
        local_llm_val = self.local_llm_in.text().strip() or "qwen2.5:3b"
        stt_val = self.stt_combo.currentText()
        tts_val = self.tts_combo.currentText()
        speaker_text = self.speaker_combo.currentText().strip()
        speaker_val = "" if speaker_text == "System Default" else speaker_text
        wake_val = self.wake_word_in.text().strip()
        try:
            followup_val = max(0.0, min(60.0, float(self.followup_sec_in.text().strip() or "8")))
        except ValueError:
            followup_val = 8.0
        hf_enabled = self.handsfree_chk.isChecked()
        barge_in_enabled = self.barge_in_chk.isChecked()
        orb_enabled = self.orb_chk.isChecked()
        startup_enabled = self.startup_chk.isChecked()
        auto_rev = self.auto_rev_chk.isChecked()

        s = self.engine.settings
        s.provider = llm_val  # type: ignore[assignment]
        s.local_llm_model = local_llm_val
        s.stt_provider = stt_val  # type: ignore[assignment]
        s.tts_provider = tts_val  # type: ignore[assignment]
        s.audio_output_device = speaker_val
        s.wake_word = wake_val
        s.conversation_timeout_seconds = followup_val
        s.handsfree_enabled = hf_enabled
        s.voice_barge_in = barge_in_enabled
        s.show_floating_orb = orb_enabled
        s.auto_approve_reversible = auto_rev

        self.player = BargeInAudioPlayer(
            output_device_query=speaker_val,
            on_audio_level=self._playback_audio_level.emit,
        )
        self.mini_hud.player = self.player
        self._tts_provider = None
        self.engine.reload_runtime_settings()

        self._show_floating_orb = orb_enabled
        self.tray_orb_act.setChecked(orb_enabled)
        self._sync_floating_orb_visibility()

        if self._allow_bg and hf_enabled != self._handsfree_enabled:
            self._toggle_handsfree()
        else:
            self._sync_handsfree_labels()

        ok_startup, startup_msg = set_windows_startup_enabled(startup_enabled)

        env_updates: dict[str, str] = {
            "NOVA_PROVIDER": llm_val,
            "NOVA_LOCAL_LLM_MODEL": local_llm_val,
            "NOVA_STT_PROVIDER": stt_val,
            "NOVA_TTS_PROVIDER": tts_val,
            "NOVA_AUDIO_OUTPUT": speaker_val,
            "NOVA_WAKE_WORD": wake_val,
            "NOVA_CONVERSATION_TIMEOUT": str(followup_val),
            "NOVA_HANDSFREE_ENABLED": "true" if hf_enabled else "false",
            "NOVA_VOICE_BARGE_IN": "true" if barge_in_enabled else "false",
            "NOVA_SHOW_FLOATING_ORB": "true" if orb_enabled else "false",
            "NOVA_AUTO_APPROVE_REVERSIBLE": "true" if auto_rev else "false",
        }
        new_gem_key = self.gemini_key_in.text().strip()
        if new_gem_key:
            s.gemini_api_key = new_gem_key
            env_updates["GEMINI_API_KEY"] = new_gem_key
            self.gemini_key_in.clear()
            self.gemini_key_in.setPlaceholderText("Configured (enter new key to replace)")
        new_groq_key = self.groq_key_in.text().strip()
        if new_groq_key:
            s.groq_api_key = new_groq_key
            env_updates["GROQ_API_KEY"] = new_groq_key
            self.groq_key_in.clear()
            self.groq_key_in.setPlaceholderText("Configured (enter new key to replace)")

        self.engine.reload_runtime_settings()

        from nova.config import get_env_file_path

        env_path = get_env_file_path()
        update_env_settings(env_path, env_updates)
        self._check_first_run_onboarding()
        self._update_provider_badge()
        status_note = "Saved & applied live."
        if not ok_startup:
            status_note = f"Saved (startup note: {startup_msg})"
        self.settings_status_lbl.setText(status_note)


_SINGLE_INSTANCE_KEY = "NOVA_Desktop_SingleInstance_v1"


def _notify_existing_instance(command: bytes = b"SHOW") -> bool:
    """If another NOVA Desktop instance is already running, wake it and return True."""
    sock = QLocalSocket()
    sock.connectToServer(_SINGLE_INSTANCE_KEY)
    if not sock.waitForConnected(250):
        return False
    sock.write(command)
    sock.flush()
    sock.waitForBytesWritten(250)
    sock.disconnectFromServer()
    return True


def launch_desktop_app(
    engine: NovaEngine,
    *,
    start_minimized_to_hud: bool = False,
    start_in_tray: bool = False,
) -> None:
    """Start the Qt event loop with a single-instance guard so two NOVAs never overlap."""
    qt_app = QApplication.instance() or QApplication(sys.argv)
    qt_app.setQuitOnLastWindowClosed(False)
    qt_app.setApplicationName("NOVA")

    # Prevent duplicate background instances (e.g. double-clicking Desktop icon while in tray)
    wake_cmd = b"HUD" if start_minimized_to_hud else (b"TRAY" if start_in_tray else b"SHOW")
    if _notify_existing_instance(wake_cmd):
        return

    QLocalServer.removeServer(_SINGLE_INSTANCE_KEY)
    ipc_server = QLocalServer(qt_app)
    ipc_server.listen(_SINGLE_INSTANCE_KEY)

    window = NovaDesktopApp(engine)

    def _on_second_instance() -> None:
        conn = ipc_server.nextPendingConnection()
        if conn is None:
            return
        conn.waitForReadyRead(250)
        msg = bytes(conn.readAll()).strip()
        conn.close()
        if msg == b"HUD":
            window.switch_to_mini_hud()
        elif msg == b"SHOW":
            window.show_full_window()

    ipc_server.newConnection.connect(_on_second_instance)

    if start_in_tray:
        # Silent background boot: no window open, floating orb appears if enabled!
        window.hide()
        window._sync_floating_orb_visibility()
    elif start_minimized_to_hud:
        window.switch_to_mini_hud()
    else:
        window.show()
    qt_app.exec()
    ipc_server.close()
    QLocalServer.removeServer(_SINGLE_INSTANCE_KEY)
