"""Frameless always-on-top PySide6 floating HUD & Windows System Tray for NOVA."""

from __future__ import annotations

import json
import sys
import threading
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QPoint, Qt, QThread, Signal
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QSystemTrayIcon,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from nova.core.engine import EngineTurnResult, NovaEngine
from nova.voice.audio_io import BargeInAudioPlayer, MicrophoneRecorder, VoiceBargeInWatcher
from nova.voice.stt import build_stt_provider
from nova.voice.tts import build_tts_provider, speak_text_pipelined

_STATE_COLORS = {
    "idle": "#22d3ee",
    "listening": "#ef4444",
    "thinking": "#38bdf8",
    "speaking": "#c084fc",
    "approval": "#f59e0b",
}


def _make_orb_icon(hex_color: str = "#22d3ee") -> QIcon:
    pixmap = QPixmap(32, 32)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QColor(hex_color))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawEllipse(4, 4, 24, 24)
    painter.end()
    return QIcon(pixmap)


class _AgentWorker(QThread):
    """Runs NovaEngine turns & optional TTS playback off the Qt UI thread."""

    finished_turn = Signal(object)
    error_occurred = Signal(str)
    status_changed = Signal(str, str)
    voice_barge_in = Signal()

    def __init__(
        self,
        engine: NovaEngine,
        *,
        objective: str | None = None,
        approval_decision: bool | None = None,
        speak_reply: bool = False,
        enable_voice_barge_in: bool = False,
        player: BargeInAudioPlayer | None = None,
        tts_provider: Any | None = None,
    ) -> None:
        super().__init__()
        self.engine = engine
        self.objective = objective
        self.approval_decision = approval_decision
        self.speak_reply = speak_reply
        self.enable_voice_barge_in = enable_voice_barge_in
        self.player = player
        self.tts_provider = tts_provider
        self._cancelled = threading.Event()

    def cancel(self) -> None:
        """Abort any ongoing or upcoming TTS playback for this turn."""
        self._cancelled.set()
        if self.player is not None:
            self.player.stop()

    def _on_voice_interrupt(self) -> None:
        self.cancel()
        self.voice_barge_in.emit()

    def run(self) -> None:
        try:
            self.status_changed.emit("thinking", "NOVA is working...")
            if self.approval_decision is not None:
                res: EngineTurnResult = self.engine.resume_approval(
                    approved=self.approval_decision
                )
            else:
                res = self.engine.submit_objective(
                    self.objective or "",
                    voice_mode=self.speak_reply,
                )
            if self._cancelled.is_set():
                return
            self.finished_turn.emit(res)

            if (
                self.speak_reply
                and res.status == "completed"
                and res.reply_text
                and not self._cancelled.is_set()
            ):
                self.status_changed.emit("speaking", "Speaking...")
                tts = self.tts_provider or build_tts_provider(self.engine.settings)
                player = self.player or BargeInAudioPlayer(
                    output_device_query=self.engine.settings.audio_output_device
                )
                with VoiceBargeInWatcher(
                    self._on_voice_interrupt,
                    enabled=self.enable_voice_barge_in,
                ):
                    speak_text_pipelined(
                        res.reply_text,
                        tts=tts,
                        player=player,
                        interrupt_check=self._cancelled.is_set,
                    )
        except Exception as exc:  # noqa: BLE001
            self.error_occurred.emit(f"{type(exc).__name__}: {exc}")
            # Never fail silently when voice is enabled and the app is closed in the tray
            if self.speak_reply and not self._cancelled.is_set():
                try:
                    self.status_changed.emit("speaking", "Speaking...")
                    tts = self.tts_provider or build_tts_provider(self.engine.settings)
                    player = self.player or BargeInAudioPlayer(
                        output_device_query=self.engine.settings.audio_output_device
                    )
                    speak_text_pipelined(
                        "Sorry, all my AI models are temporarily unavailable right now. Please try again in a moment.",
                        tts=tts,
                        player=player,
                        interrupt_check=self._cancelled.is_set,
                    )
                except Exception:  # noqa: BLE001, S110
                    pass
        finally:
            self.status_changed.emit("idle", "Ready")


class _VoiceCaptureWorker(QThread):
    """Records one push-to-talk / auto-stop utterance and transcribes it off the Qt UI thread."""

    transcript_ready = Signal(str)
    error_occurred = Signal(str)

    def __init__(self, engine: NovaEngine) -> None:
        super().__init__()
        self.engine = engine
        self._stop_flag = False

    def request_stop(self) -> None:
        self._stop_flag = True

    def run(self) -> None:
        try:
            recorder = MicrophoneRecorder(
                vad_threshold=self.engine.settings.vad_energy_threshold
            )
            wav_bytes = recorder.record_push_to_talk(
                is_key_down=lambda: False,
                force_toggle=True,
                manual_stop_check=lambda: self._stop_flag,
                max_seconds=25.0,
                silence_stop_seconds=1.1,
            )
            if not wav_bytes:
                self.error_occurred.emit("No speech detected.")
                return
            stt = build_stt_provider(self.engine.settings)
            text = stt.transcribe(wav_bytes, language=self.engine.settings.stt_language)
            if not text:
                self.error_occurred.emit("Couldn't catch any words—try speaking again.")
                return
            self.transcript_ready.emit(text)
        except Exception as exc:  # noqa: BLE001
            self.error_occurred.emit(f"Voice error: {exc}")


class NovaFloatingHUD(QWidget):
    """Sleek draggable always-on-top glassmorphic command pill for NOVA."""

    def __init__(
        self,
        engine: NovaEngine,
        *,
        on_expand_to_app: Callable[[], None] | None = None,
        on_hide: Callable[[], None] | None = None,
        manage_tray: bool = True,
        player: BargeInAudioPlayer | None = None,
    ) -> None:
        super().__init__()
        self.engine = engine
        self._on_expand_to_app = on_expand_to_app
        self._on_hide = on_hide
        self._manage_tray = manage_tray
        self.player = player or BargeInAudioPlayer(
            output_device_query=engine.settings.audio_output_device
        )
        self._drag_pos: QPoint | None = None
        self._agent_worker: _AgentWorker | None = None
        self._voice_worker: _VoiceCaptureWorker | None = None
        self._speak_responses = True
        self.tray: QSystemTrayIcon | None = None

        self._setup_window()
        self._build_ui()
        if self._manage_tray:
            self._setup_tray()
        self._position_bottom_center()

    def _setup_window(self) -> None:
        self.setWindowTitle("NOVA HUD")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setMinimumWidth(540)
        self.setMaximumWidth(640)

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 10, 10, 10)

        self.card = QFrame()
        self.card.setObjectName("novaCard")
        self.card.setStyleSheet(
            """
            * { font-family: 'Segoe UI Variable', 'Segoe UI', sans-serif; }
            #novaCard {
                background-color: rgba(13, 15, 20, 246);
                border: 1px solid rgba(255, 255, 255, 24);
                border-radius: 18px;
            }
            QLabel { color: #e4e4e7; background: transparent; }
            QLineEdit {
                background-color: #161922;
                color: #fafafa;
                border: 1px solid #272b38;
                border-radius: 11px;
                padding: 8px 13px;
                font-size: 13px;
            }
            QLineEdit:focus { border: 1px solid #38bdf8; }
            QPushButton {
                background-color: #181b24;
                color: #d4d4d8;
                border: 1px solid #272b38;
                border-radius: 9px;
                padding: 5px 11px;
                font-size: 11px;
                font-weight: 600;
            }
            QPushButton:hover { background-color: #232735; border-color: #38bdf8; color: #ffffff; }
            QTextEdit {
                background-color: #11131a;
                color: #d4d4d8;
                border: 1px solid #1f2330;
                border-radius: 10px;
                padding: 10px;
                font-size: 12px;
            }
            """
        )

        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(16, 12, 16, 12)
        card_layout.setSpacing(10)

        # Top pill row: Status orb + title + status text + voice toggle + expand + hide button
        top_row = QHBoxLayout()
        self.orb = QLabel("●")
        self.orb.setStyleSheet("color: #22d3ee; font-size: 15px;")
        self.title_lbl = QLabel("NOVA")
        self.title_lbl.setStyleSheet(
            "font-weight: 700; font-size: 13px; letter-spacing: 1.1px; color: #fafafa;"
        )
        self.status_lbl = QLabel("Ready")
        self.status_lbl.setStyleSheet("font-size: 11px; color: #71717a;")

        self.tts_btn = QPushButton("Voice: On")
        self.tts_btn.setFixedHeight(26)
        self.tts_btn.clicked.connect(self._toggle_tts)

        self.undo_btn = QPushButton("Undo")
        self.undo_btn.setFixedHeight(26)
        self.undo_btn.clicked.connect(self._undo_last)

        self.expand_btn: QPushButton | None = None
        if self._on_expand_to_app is not None:
            self.expand_btn = QPushButton("Full App")
            self.expand_btn.setFixedHeight(26)
            self.expand_btn.setToolTip("Open Full NOVA Desktop App")
            self.expand_btn.clicked.connect(self._expand_to_full_app)

        self.min_btn = QPushButton("—")
        self.min_btn.setFixedSize(26, 26)
        self.min_btn.setToolTip("Minimize to Ambient Pill / System Tray")
        self.min_btn.clicked.connect(self._hide_hud)

        top_row.addWidget(self.orb)
        top_row.addWidget(self.title_lbl)
        top_row.addWidget(self.status_lbl)
        top_row.addStretch()
        top_row.addWidget(self.tts_btn)
        top_row.addWidget(self.undo_btn)
        if self.expand_btn is not None:
            top_row.addWidget(self.expand_btn)
        top_row.addWidget(self.min_btn)
        card_layout.addLayout(top_row)

        # Input row: Quick command bar + Mic button + Send button
        input_row = QHBoxLayout()
        self.input_box = QLineEdit()
        self.input_box.setPlaceholderText("Ask NOVA anything...")
        self.input_box.returnPressed.connect(self._on_submit_text)

        self.mic_btn = QPushButton("Speak")
        self.mic_btn.setFixedHeight(34)
        self.mic_btn.clicked.connect(self._on_mic_clicked)

        self.send_btn = QPushButton("↑")
        self.send_btn.setFixedSize(34, 34)
        self.send_btn.setStyleSheet(
            "background-color: #f4f4f5; color: #09090b; border: none; "
            "border-radius: 17px; font-size: 14px; font-weight: 700;"
        )
        self.send_btn.clicked.connect(self._on_submit_text)

        input_row.addWidget(self.input_box, stretch=1)
        input_row.addWidget(self.mic_btn)
        input_row.addWidget(self.send_btn)
        card_layout.addLayout(input_row)

        # Inline Permission Approval Drawer (hidden until a CONFIRM_REQUIRED tool triggers)
        self.approval_frame = QFrame()
        self.approval_frame.setStyleSheet(
            "background-color: rgba(120, 53, 15, 210); border: 1px solid #f59e0b; border-radius: 10px;"
        )
        app_layout = QVBoxLayout(self.approval_frame)
        app_layout.setContentsMargins(10, 8, 10, 8)
        self.approval_lbl = QLabel("")
        self.approval_lbl.setWordWrap(True)
        app_btns = QHBoxLayout()
        approve_btn = QPushButton("✓ Approve")
        approve_btn.setStyleSheet("background-color: #15803d; color: white;")
        approve_btn.clicked.connect(lambda: self._resolve_approval(True))
        deny_btn = QPushButton("✕ Deny")
        deny_btn.setStyleSheet("background-color: #b91c1c; color: white;")
        deny_btn.clicked.connect(lambda: self._resolve_approval(False))
        app_btns.addStretch()
        app_btns.addWidget(deny_btn)
        app_btns.addWidget(approve_btn)
        app_layout.addWidget(self.approval_lbl)
        app_layout.addLayout(app_btns)
        self.approval_frame.hide()
        card_layout.addWidget(self.approval_frame)

        # Collapsible Response & Tool Trace Drawer
        self.output_box = QTextEdit()
        self.output_box.setReadOnly(True)
        self.output_box.setMaximumHeight(190)
        self.output_box.hide()
        card_layout.addWidget(self.output_box)

        outer.addWidget(self.card)

    def _setup_tray(self) -> None:
        self.tray = QSystemTrayIcon(_make_orb_icon("#22d3ee"), self)
        self.tray.setToolTip("NOVA — Personal AI Computer Agent")
        menu = QMenu()

        show_act = QAction("Show / Hide NOVA HUD", self)
        show_act.triggered.connect(self._toggle_visibility)
        undo_act = QAction("Undo Last Reversible Action", self)
        undo_act.triggered.connect(self._undo_last)
        quit_act = QAction("Quit NOVA", self)
        quit_act.triggered.connect(self._quit_app)

        menu.addAction(show_act)
        menu.addAction(undo_act)
        menu.addSeparator()
        menu.addAction(quit_act)

        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

    def _position_bottom_center(self) -> None:
        screen = QApplication.primaryScreen()
        if screen:
            geom = screen.availableGeometry()
            self.adjustSize()
            x = geom.x() + (geom.width() - self.width()) // 2
            y = geom.y() + geom.height() - self.height() - 48
            self.move(x, y)

    def _set_state(self, state: str, label: str) -> None:
        color = _STATE_COLORS.get(state, "#22d3ee")
        self.orb.setStyleSheet(f"color: {color}; font-size: 16px;")
        self.status_lbl.setText(label)

    def _toggle_tts(self) -> None:
        self._speak_responses = not self._speak_responses
        self.tts_btn.setText("Voice: On" if self._speak_responses else "Voice: Off")
        if not self._speak_responses:
            self.player.stop()

    def _toggle_visibility(self) -> None:
        if self.isVisible():
            self.hide()
        else:
            self.show()
            self.raise_()
            self.activateWindow()
            self.input_box.setFocus()

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in {
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        }:
            self._toggle_visibility()

    def _undo_last(self) -> None:
        try:
            res = self.engine.undo.undo_latest()
            self._show_output(f"✓ Undo complete: {res['rollback_result']}")
        except (ValueError, OSError) as exc:
            self._show_output(f"Undo: {exc}")

    def _show_output(self, text: str) -> None:
        self.output_box.setPlainText(text)
        self.output_box.show()
        self.adjustSize()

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
        self.player.stop()
        self._set_state("listening", "Listening...")
        self.mic_btn.setText("Stop")
        self._voice_worker = _VoiceCaptureWorker(self.engine)
        self._voice_worker.transcript_ready.connect(self._on_voice_transcript)
        self._voice_worker.error_occurred.connect(self._on_voice_error)
        self._voice_worker.start()

    def _on_voice_transcript(self, text: str) -> None:
        self.mic_btn.setText("Speak")
        self._run_objective(text)

    def _on_voice_error(self, err: str) -> None:
        self.mic_btn.setText("Speak")
        self._set_state("idle", "Ready")
        self._show_output(err)

    def _run_objective(self, objective: str) -> None:
        self.player.stop()
        self.approval_frame.hide()
        self._show_output(f"You: {objective}\n\nWorking...")
        self._agent_worker = _AgentWorker(
            self.engine,
            objective=objective,
            speak_reply=self._speak_responses,
            player=self.player,
        )
        self._agent_worker.status_changed.connect(self._set_state)
        self._agent_worker.finished_turn.connect(self._on_turn_finished)
        self._agent_worker.error_occurred.connect(self._on_agent_error)
        self._agent_worker.start()

    def _resolve_approval(self, approved: bool) -> None:
        self.approval_frame.hide()
        self._agent_worker = _AgentWorker(
            self.engine,
            approval_decision=approved,
            speak_reply=self._speak_responses,
            player=self.player,
        )
        self._agent_worker.status_changed.connect(self._set_state)
        self._agent_worker.finished_turn.connect(self._on_turn_finished)
        self._agent_worker.error_occurred.connect(self._on_agent_error)
        self._agent_worker.start()

    def _on_turn_finished(self, res: EngineTurnResult) -> None:
        tool_lines = [
            f"⚙ {ev.tool_name}: {ev.summary}"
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
            self.adjustSize()
            return

        prefix = ("\n".join(tool_lines) + "\n\n") if tool_lines else ""
        self._show_output(f"{prefix}{res.reply_text}")

    def _on_agent_error(self, err: str) -> None:
        self._set_state("idle", "Error")
        self._show_output(f"Error: {err}")

    def _hide_hud(self) -> None:
        self.hide()
        if self._on_hide is not None:
            self._on_hide()

    def _expand_to_full_app(self) -> None:
        self.hide()
        if self._on_expand_to_app is not None:
            self._on_expand_to_app()

    def _quit_app(self) -> None:
        self.player.stop()
        if self.tray is not None:
            self.tray.hide()
        QApplication.quit()

    # Drag window smoothly from anywhere on the dark card background
    def mousePressEvent(self, event: Any) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event: Any) -> None:
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)

    def mouseReleaseEvent(self, _event: Any) -> None:
        self._drag_pos = None


def launch_desktop_hud(engine: NovaEngine) -> None:
    """Start the Qt event loop and display NOVA's floating HUD + System Tray."""
    qt_app = QApplication.instance() or QApplication(sys.argv)
    qt_app.setQuitOnLastWindowClosed(False)
    hud = NovaFloatingHUD(engine)
    hud.show()
    qt_app.exec()
