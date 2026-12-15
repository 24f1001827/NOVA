"""NOVA Ambient Listening Interface — 4-state translucent glass pill with 3-layer organic waveform.

States:
- IDLE: Compact (~176x48), almost invisible dark glass pill with subtle breathing violet dot.
- LISTENING: Smoothly expands (~286x62) with gentle background ripples + 3-layer organic
  purple/indigo waveform reacting to real live microphone amplitude.
- THINKING: Smoothly morphs (~244x60) into a rotating violet-indigo ring + "Thinking...".
- SPEAKING: Smoothly expands (~286x62) with the 3-layer organic waveform reacting to NOVA's
  real outgoing TTS audio amplitude + "Speaking".
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QPoint, QRectF, Qt, QTimer
from PySide6.QtGui import (
    QAction,
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import QApplication, QMenu, QWidget

_VIOLET = QColor("#8B5CF6")
_INDIGO = QColor("#6366F1")
_LAVENDER = QColor("#C4B5FD")
_AMBER = QColor("#F59E0B")
_ROSE = QColor("#F43F5E")

_CANVAS_W = 360
_CANVAS_H = 116

_STATE_TARGETS: dict[str, tuple[float, float]] = {
    "idle": (176.0, 48.0),
    "listening": (286.0, 62.0),
    "thinking": (244.0, 60.0),
    "speaking": (286.0, 62.0),
    "approval": (268.0, 60.0),
    "error": (268.0, 58.0),
}


class NovaStatusOrbOverlay(QWidget):
    """Frameless, non-focus-stealing Ambient Listening Pill living at the bottom-center of Windows."""

    def __init__(
        self,
        *,
        on_open_hud: Callable[[], None],
        on_open_app: Callable[[], None],
        on_toggle_handsfree: Callable[[], None],
        on_hide_orb: Callable[[], None],
        on_barge_in: Callable[[], None],
    ) -> None:
        super().__init__()
        self._on_open_hud = on_open_hud
        self._on_open_app = on_open_app
        self._on_toggle_handsfree = on_toggle_handsfree
        self._on_hide_orb = on_hide_orb
        self._on_barge_in = on_barge_in

        self._state = "idle"
        self._status_text = "NOVA"
        self._cur_w, self._cur_h = _STATE_TARGETS["idle"]
        self._target_w, self._target_h = _STATE_TARGETS["idle"]
        self._glow_alpha = 0.14
        self._target_glow = 0.14

        self._phase = 0.0
        self._spin_angle = 0.0
        self._ripple_phase = 0.0
        self._audio_target = 0.0
        self._audio_smooth = 0.0

        self._drag_pos: QPoint | None = None
        self._press_global: QPoint | None = None
        self._user_moved = False

        self._setup_window()
        self._position_bottom_center()

        # 50fps smooth animation clock (low CPU, runs slowly in idle and fluidly when active)
        self._timer = QTimer(self)
        self._timer.setInterval(20)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def _setup_window(self) -> None:
        self.setWindowTitle("NOVA Ambient Pill")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFixedSize(_CANVAS_W, _CANVAS_H)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def _position_bottom_center(self) -> None:
        screen = QApplication.primaryScreen()
        if not screen:
            return
        geom = screen.availableGeometry()
        x = geom.x() + (geom.width() - _CANVAS_W) // 2
        y = geom.y() + geom.height() - _CANVAS_H - 6
        self.move(x, y)

    def set_audio_level(self, level: float) -> None:
        """Feed live normalized (0.0..1.0) mic or TTS amplitude into the organic waveform."""
        self._audio_target = max(0.0, min(1.0, float(level)))

    def set_status(self, state: str, text: str = "") -> None:
        """Transition smoothly between idle, listening, thinking, speaking, and approval."""
        normalized = state if state in _STATE_TARGETS else "idle"
        self._state = normalized
        self._target_w, self._target_h = _STATE_TARGETS[normalized]
        self._target_glow = 0.14 if normalized == "idle" else 0.78

        if normalized == "idle":
            self._status_text = "NOVA"
            self._audio_target = 0.0
        elif normalized == "listening":
            self._status_text = "Listening"
        elif normalized == "thinking":
            self._status_text = "Thinking..."
            self._audio_target = 0.0
        elif normalized == "speaking":
            self._status_text = "Speaking"
        elif normalized == "approval":
            self._status_text = "Approval"
            self._audio_target = 0.0
        elif normalized == "error":
            self._status_text = (text or "Model error")[:22]
            self._audio_target = 0.0

        self.setToolTip(
            f"NOVA — {text or self._status_text} (Click for HUD, double-click for App, drag to move)"
        )
        self.update()

    def show_brief_notice(self, text: str, *, state: str = "error", duration_ms: int = 2600) -> None:
        """Briefly show a status/error notice on the Ambient Pill before returning to idle."""
        self.set_status(state, text)
        QTimer.singleShot(duration_ms, lambda: self.set_status("idle", "Ready"))

    def _tick(self) -> None:
        # Smooth ~280ms exponential ease for pill dimensions & ambient glow
        ease = 0.18
        self._cur_w += (self._target_w - self._cur_w) * ease
        self._cur_h += (self._target_h - self._cur_h) * ease
        self._glow_alpha += (self._target_glow - self._glow_alpha) * 0.14

        # Smooth organic audio envelope (fast attack, gentle decay)
        if self._state in {"listening", "speaking"}:
            # Keep a subtle living baseline even during brief pauses between words
            floor_motion = 0.16 + 0.06 * math.sin(self._phase * 1.4)
            target = max(self._audio_target, floor_motion)
        else:
            target = 0.0
        rate = 0.34 if target > self._audio_smooth else 0.16
        self._audio_smooth += (target - self._audio_smooth) * rate

        # Advance phase clocks
        speed = 0.032 if self._state == "idle" else 0.11
        self._phase = (self._phase + speed) % (math.tau * 100.0)
        self._spin_angle = (self._spin_angle + 6.5) % 360.0
        self._ripple_phase = (self._ripple_phase + 0.018) % 1.0

        if self.isVisible():
            self.update()

    def _pill_rect(self) -> QRectF:
        x = (_CANVAS_W - self._cur_w) / 2.0
        y = (_CANVAS_H - self._cur_h) / 2.0
        return QRectF(x, y, self._cur_w, self._cur_h)

    # ------------------------------------------------------------------
    # Custom 60fps QPainter Rendering (3-Layer Organic Waveform + Glass Pill)
    # ------------------------------------------------------------------
    def paintEvent(self, _event: object) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)

        rect = self._pill_rect()
        cx, cy = rect.center().x(), rect.center().y()
        radius = rect.height() / 2.0
        is_amber = self._state == "approval"
        is_error = self._state == "error"
        primary = _ROSE if is_error else (_AMBER if is_amber else _VIOLET)
        secondary = (
            QColor("#E11D48")
            if is_error
            else (QColor("#F97316") if is_amber else _INDIGO)
        )

        # ---- LAYER 1 (Background): Soft purple ambient glow & expanding light ripples ----
        if self._glow_alpha > 0.16:
            # Ambient halo behind the pill
            glow_rx = rect.width() * 0.62
            glow_ry = rect.height() * 0.92
            halo = QRadialGradient(cx, cy, glow_rx)
            c0 = QColor(primary)
            c0.setAlpha(int(68 * self._glow_alpha))
            c1 = QColor(secondary)
            c1.setAlpha(int(28 * self._glow_alpha))
            c2 = QColor(primary)
            c2.setAlpha(0)
            halo.setColorAt(0.0, c0)
            halo.setColorAt(0.55, c1)
            halo.setColorAt(1.0, c2)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(halo)
            painter.drawEllipse(QRectF(cx - glow_rx, cy - glow_ry, glow_rx * 2, glow_ry * 2))

            # Gentle expanding light ripples during Listening & Speaking
            if self._state in {"listening", "speaking"}:
                for offset in (0.0, 0.5):
                    rp = (self._ripple_phase + offset) % 1.0
                    expand = 6.0 + rp * 24.0
                    r_rect = rect.adjusted(-expand, -expand * 0.62, expand, expand * 0.62)
                    r_color = QColor(primary)
                    r_color.setAlpha(int((1.0 - rp) * 72 * (0.6 + 0.4 * self._audio_smooth)))
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    painter.setPen(QPen(r_color, 1.4))
                    painter.drawRoundedRect(r_rect, r_rect.height() / 2.0, r_rect.height() / 2.0)

        # ---- Glass Pill Body ----
        pill_path = QPainterPath()
        pill_path.addRoundedRect(rect, radius, radius)

        bg_alpha = 186 if self._state == "idle" else 232
        bg_grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
        bg_grad.setColorAt(0.0, QColor(15, 16, 26, bg_alpha))
        bg_grad.setColorAt(1.0, QColor(10, 11, 18, bg_alpha))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(bg_grad)
        painter.drawPath(pill_path)

        # Subtle violet glass border
        border_grad = QLinearGradient(rect.left(), rect.top(), rect.right(), rect.bottom())
        b_alpha = 85 if self._state == "idle" else 195
        b1 = QColor(primary)
        b1.setAlpha(b_alpha)
        b2 = QColor(secondary)
        b2.setAlpha(int(b_alpha * 0.65))
        border_grad.setColorAt(0.0, b1)
        border_grad.setColorAt(1.0, b2)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(border_grad, 1.25))
        painter.drawPath(pill_path)

        # Clip interior visuals cleanly to the rounded glass pill
        painter.save()
        painter.setClipPath(pill_path)

        if self._state == "idle":
            self._paint_idle_content(painter, rect)
        elif self._state in {"listening", "speaking"}:
            self._paint_organic_waveform_content(painter, rect, primary, secondary)
        else:
            self._paint_thinking_ring_content(painter, rect, primary, secondary)

        painter.restore()
        painter.end()

    def _paint_idle_content(self, painter: QPainter, rect: QRectF) -> None:
        """Minimal, almost-invisible idle pill with subtle breathing violet core & 'NOVA'."""
        breath = 0.5 + 0.5 * math.sin(self._phase)
        cy = rect.center().y()
        orb_x = rect.left() + 28.0

        # Subtle breathing aura
        orb_r = 10.5 + 2.2 * breath
        grad = QRadialGradient(orb_x, cy, orb_r)
        c_mid = QColor(_VIOLET)
        c_mid.setAlpha(int(140 + 55 * breath))
        c_edge = QColor(_INDIGO)
        c_edge.setAlpha(0)
        grad.setColorAt(0.0, QColor(244, 244, 255, int(190 + 45 * breath)))
        grad.setColorAt(0.42, c_mid)
        grad.setColorAt(1.0, c_edge)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(grad)
        painter.drawEllipse(QRectF(orb_x - orb_r, cy - orb_r, orb_r * 2, orb_r * 2))

        # Clean NOVA wordmark
        font = QFont("Segoe UI Variable Text", 10, QFont.Weight.DemiBold)
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.8)
        painter.setFont(font)
        painter.setPen(QColor(228, 228, 238, 210))
        painter.drawText(
            QRectF(rect.left() + 48, rect.top(), 84, rect.height()),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            "NOVA",
        )

        # Tiny wake-word standby dot on the right (separate from active recording)
        dot_x = rect.right() - 22.0
        dot_c = QColor(_VIOLET)
        dot_c.setAlpha(int(95 + 75 * breath))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(dot_c)
        painter.drawEllipse(QRectF(dot_x - 3.0, cy - 3.0, 6.0, 6.0))

    def _paint_organic_waveform_content(
        self,
        painter: QPainter,
        rect: QRectF,
        primary: QColor,
        secondary: QColor,
    ) -> None:
        """3-layer organic waveform (ambient tint + flowing fluid wave + reactive vertical bars)."""
        cy = rect.center().y()
        wave_left = rect.left() + 22.0
        wave_right = rect.right() - 102.0
        wave_w = max(80.0, wave_right - wave_left)
        amp = self._audio_smooth

        # Layer 1 (Interior subtle purple tint)
        tint = QRadialGradient(wave_left + wave_w * 0.5, cy, wave_w * 0.6)
        t0 = QColor(primary)
        t0.setAlpha(int(36 + 38 * amp))
        t1 = QColor(secondary)
        t1.setAlpha(0)
        tint.setColorAt(0.0, t0)
        tint.setColorAt(1.0, t1)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(tint)
        painter.drawRect(rect)

        # Layer 2 (Middle): Continuous flowing organic fluid wave (two phased harmonics)
        for harmonic, alpha, width in ((1.0, 115, 2.0), (1.7, 70, 1.4)):
            path = QPainterPath()
            steps = 36
            for i in range(steps + 1):
                u = i / steps
                x = wave_left + u * wave_w
                # Taper cleanly to zero at left & right edges (Hanning window)
                envelope = math.sin(u * math.pi) ** 1.4
                y_off = (
                    math.sin(u * math.tau * 2.1 * harmonic - self._phase * (1.2 + 0.3 * harmonic))
                    * (6.0 + 14.0 * amp)
                    * envelope
                )
                if i == 0:
                    path.moveTo(x, cy + y_off)
                else:
                    path.lineTo(x, cy + y_off)
            wave_grad = QLinearGradient(wave_left, cy, wave_right, cy)
            c_a = QColor(secondary)
            c_a.setAlpha(alpha)
            c_b = QColor(primary)
            c_b.setAlpha(min(255, alpha + 45))
            wave_grad.setColorAt(0.0, c_a)
            wave_grad.setColorAt(0.5, c_b)
            wave_grad.setColorAt(1.0, c_a)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(wave_grad, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawPath(path)

        # Layer 3 (Foreground): Organic vertical rounded bars responding to real audio amplitude
        num_bars = 13
        bar_w = 3.2
        gap = (wave_w - num_bars * bar_w) / max(1, num_bars - 1)
        for idx in range(num_bars):
            u = idx / (num_bars - 1)
            envelope = math.sin(u * math.pi) ** 1.15
            organic_mod = 0.58 + 0.42 * math.sin(self._phase * 1.65 + idx * 0.72)
            bar_h = max(5.0, (7.0 + 29.0 * amp * organic_mod) * (0.35 + 0.65 * envelope))
            bx = wave_left + idx * (bar_w + gap)
            by = cy - bar_h / 2.0

            bar_grad = QLinearGradient(bx, by, bx, by + bar_h)
            bar_grad.setColorAt(0.0, _LAVENDER)
            bar_grad.setColorAt(0.5, primary)
            bar_grad.setColorAt(1.0, secondary)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(bar_grad)
            painter.drawRoundedRect(QRectF(bx, by, bar_w, bar_h), bar_w / 2.0, bar_w / 2.0)

        # State label on the right ("Listening" / "Speaking")
        font = QFont("Segoe UI Variable Text", 10, QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.setPen(QColor(244, 244, 250, 235))
        painter.drawText(
            QRectF(wave_right + 12.0, rect.top(), 84.0, rect.height()),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self._status_text,
        )

    def _paint_thinking_ring_content(
        self,
        painter: QPainter,
        rect: QRectF,
        primary: QColor,
        secondary: QColor,
    ) -> None:
        """Rotating glowing violet-indigo ring + 'Thinking...' (or amber ring for Approval)."""
        cy = rect.center().y()
        ring_cx = rect.left() + 38.0
        ring_r = 12.0
        ring_rect = QRectF(ring_cx - ring_r, cy - ring_r, ring_r * 2, ring_r * 2)

        # Subtle track ring
        track_c = QColor(primary)
        track_c.setAlpha(45)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(track_c, 2.6))
        painter.drawEllipse(ring_rect)

        # Rotating glowing arc
        arc_grad = QLinearGradient(ring_rect.topLeft(), ring_rect.bottomRight())
        arc_grad.setColorAt(0.0, _LAVENDER if self._state != "approval" else QColor("#FDE68A"))
        arc_grad.setColorAt(0.5, primary)
        arc_grad.setColorAt(1.0, secondary)
        pen = QPen(arc_grad, 2.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.drawArc(ring_rect, int(-self._spin_angle * 16), 125 * 16)

        font = QFont("Segoe UI Variable Text", 10, QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.setPen(QColor(244, 244, 250, 235))
        painter.drawText(
            QRectF(ring_cx + 24.0, rect.top(), rect.width() - 78.0, rect.height()),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self._status_text,
        )

    # ------------------------------------------------------------------
    # Mouse Interactions: Drag to reposition, Click for HUD/barge-in, Right-Click menu
    # ------------------------------------------------------------------
    def mousePressEvent(self, event: Any) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_global = event.globalPosition().toPoint()
            self._drag_pos = self._press_global - self.frameGeometry().topLeft()
        elif event.button() == Qt.MouseButton.RightButton:
            self._show_context_menu(event.globalPosition().toPoint())

    def mouseMoveEvent(self, event: Any) -> None:
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            cur = event.globalPosition().toPoint()
            if self._press_global is not None and (cur - self._press_global).manhattanLength() > 5:
                self._user_moved = True
                self.move(cur - self._drag_pos)

    def mouseReleaseEvent(self, event: Any) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._press_global is not None:
            dist = (event.globalPosition().toPoint() - self._press_global).manhattanLength()
            if dist <= 5:
                if self._state == "speaking":
                    self._on_barge_in()
                else:
                    self._on_open_hud()
        self._drag_pos = None
        self._press_global = None

    def mouseDoubleClickEvent(self, _event: Any) -> None:
        self._on_open_app()

    def _show_context_menu(self, global_pos: QPoint) -> None:
        menu = QMenu(self)
        hud_act = QAction("Open Mini-HUD", self)
        hud_act.triggered.connect(self._on_open_hud)
        app_act = QAction("Open NOVA Desktop App", self)
        app_act.triggered.connect(self._on_open_app)
        hf_act = QAction("Toggle Hands-Free Listening", self)
        hf_act.triggered.connect(self._on_toggle_handsfree)
        hide_act = QAction("Hide Ambient Pill", self)
        hide_act.triggered.connect(self._on_hide_orb)

        menu.addAction(hud_act)
        menu.addAction(app_act)
        menu.addSeparator()
        menu.addAction(hf_act)
        menu.addAction(hide_act)
        menu.exec(global_pos)
