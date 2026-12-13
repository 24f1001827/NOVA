"""Custom NOVA application icon generator for Windows shortcuts, Taskbar, and Qt UI."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap, QRadialGradient


def generate_nova_ico(output_path: Path) -> Path:
    """Render a crisp multi-resolution glowing cyan/indigo NOVA .ico file."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Rounded dark-slate app badge background
    draw.rounded_rectangle(
        [(10, 10), (size - 10, size - 10)],
        radius=56,
        fill=(15, 23, 42, 255),
        outline=(56, 189, 248, 220),
        width=6,
    )

    # Outer cyan aura ring
    draw.ellipse(
        [(46, 46), (size - 46, size - 46)],
        fill=(14, 116, 144, 95),
        outline=(34, 211, 238, 230),
        width=5,
    )

    # Inner glowing core
    draw.ellipse(
        [(78, 78), (size - 78, size - 78)],
        fill=(56, 189, 248, 235),
    )

    # Bright 4-point star sparkle at center
    cx, cy = size // 2, size // 2
    star = [
        (cx, cy - 64),
        (cx + 16, cy - 16),
        (cx + 64, cy),
        (cx + 16, cy + 16),
        (cx, cy + 64),
        (cx - 16, cy + 16),
        (cx - 64, cy),
        (cx - 16, cy - 16),
    ]
    draw.polygon(star, fill=(248, 250, 252, 255))

    img.save(
        output_path,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    return output_path


def build_app_qicon(accent_hex: str = "#22d3ee") -> QIcon:
    """Build a crisp native QIcon for Qt window titlebars and system tray."""
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    # Dark rounded badge
    painter.setBrush(QColor("#0f172a"))
    painter.setPen(QColor(accent_hex))
    painter.drawRoundedRect(3, 3, 58, 58, 14, 14)

    # Glowing radial core
    grad = QRadialGradient(32, 32, 22)
    grad.setColorAt(0.0, QColor("#f8fafc"))
    grad.setColorAt(0.45, QColor(accent_hex))
    grad.setColorAt(1.0, QColor(15, 23, 42, 0))
    painter.setBrush(grad)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawEllipse(10, 10, 44, 44)

    painter.end()
    return QIcon(pixmap)
