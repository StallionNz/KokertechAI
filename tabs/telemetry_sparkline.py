"""
tabs/telemetry_sparkline.py — Live Ambient Cockpit Telemetry Sparkline Widget.

Renders real-time hardware telemetry in the desktop status bar:
- Token generation velocity sparkline (t/s over rolling window)
- Compact VRAM capacity gauge bar (used vs capacity)
- Speculative drafting speedup & acceptance gauge
- High-DPI QPainter rendering with smooth gradient fill and antialiasing
"""

from __future__ import annotations

import math
from collections import deque
from typing import Deque, Optional

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)
from PyQt6.QtWidgets import QWidget


def _safe_float(value, default: float = 0.0) -> float:
    """Coerce possibly-None/non-numeric probe values into a finite float."""
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    if math.isnan(out) or math.isinf(out):
        return default
    return out


class TelemetrySparklineWidget(QWidget):
    """Executive Cockpit telemetry widget for live status bar monitoring."""

    def __init__(self, parent: Optional[QWidget] = None, max_samples: int = 40):
        super().__init__(parent)
        self.setMinimumSize(260, 26)
        self.setMaximumHeight(30)
        self._samples: Deque[float] = deque(maxlen=max_samples)
        self._vram_used_gb: float = 0.0
        self._vram_total_gb: float = 0.0
        self._draft_speedup: float = 1.0
        self._draft_acceptance: float = 0.0
        self._is_speculative: bool = False

        # Pre-seed with resting zero samples
        for _ in range(max_samples):
            self._samples.append(0.0)

        self._update_tooltip()

    def add_tps_sample(self, tps: float):
        """Append a token-per-second measurement and trigger visual repaint [ENH-43]."""
        try:
            val = float(tps)
            if math.isnan(val) or math.isinf(val):
                val = 0.0
            else:
                val = max(0.0, val)
        except (ValueError, TypeError):
            val = 0.0
        self._samples.append(val)
        self._update_tooltip()
        self.update()

    def set_vram(self, used_mb: float, total_mb: float):
        """Update VRAM capacity numbers."""
        self._vram_used_gb = max(0.0, _safe_float(used_mb) / 1024.0)
        self._vram_total_gb = max(0.0, _safe_float(total_mb) / 1024.0)
        self._update_tooltip()
        self.update()

    def set_draft_stats(self, speedup: float, acceptance_rate: float):
        """Update speculative drafting speedup multiplier and acceptance percentage."""
        self._draft_speedup = max(1.0, _safe_float(speedup, 1.0))
        self._draft_acceptance = max(0.0, min(100.0, _safe_float(acceptance_rate)))
        self._is_speculative = self._draft_speedup > 1.01
        self._update_tooltip()
        self.update()

    def reset(self):
        """Reset all telemetry buffers to idle baselines."""
        self._samples.clear()
        for _ in range(self._samples.maxlen or 40):
            self._samples.append(0.0)
        self._draft_speedup = 1.0
        self._draft_acceptance = 0.0
        self._is_speculative = False
        self._update_tooltip()
        self.update()

    def _update_tooltip(self):
        latest_tps = self._samples[-1] if self._samples else 0.0
        vram_pct = (
            (self._vram_used_gb / self._vram_total_gb * 100.0)
            if self._vram_total_gb > 0
            else 0.0
        )
        draft_str = (
            f"{self._draft_speedup:.2f}x ({self._draft_acceptance:.0f}% accepted)"
            if self._is_speculative
            else "Direct Single-Model"
        )
        self.setToolTip(
            f"⚡ Executive Telemetry Cockpit\n"
            f"• Velocity: {latest_tps:.1f} tokens/sec\n"
            f"• VRAM Footprint: {self._vram_used_gb:.1f} / {self._vram_total_gb:.1f} GB ({vram_pct:.0f}%)\n"
            f"• Speculative Inference: {draft_str}"
        )

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        w = float(self.width())
        h = float(self.height())

        # Outer background pill
        bg_rect = QRectF(0.0, 1.0, w, h - 2.0)
        painter.setPen(QPen(QColor(51, 65, 85, 160), 1))
        painter.setBrush(QBrush(QColor(15, 23, 42, 220)))
        painter.drawRoundedRect(bg_rect, 5.0, 5.0)

        # ── 1. Sparkline graph (left ~110px) ──
        spark_w = min(120.0, w * 0.42)
        spark_h = h - 6.0
        spark_x = 4.0
        spark_y = 3.0

        samples = list(self._samples)
        max_val = max(10.0, max(samples))
        n = len(samples)

        if n > 1:
            pts: list[QPointF] = []
            dx = spark_w / float(n - 1)
            for i, val in enumerate(samples):
                ratio = min(1.0, max(0.0, val / max_val))
                py = spark_y + spark_h - (ratio * (spark_h - 2.0))
                px = spark_x + (i * dx)
                pts.append(QPointF(px, py))

            # Translucent gradient fill under curve
            path = QPainterPath()
            path.moveTo(spark_x, spark_y + spark_h)
            for pt in pts:
                path.lineTo(pt)
            path.lineTo(pts[-1].x(), spark_y + spark_h)
            path.closeSubpath()

            grad = QLinearGradient(spark_x, spark_y, spark_x, spark_y + spark_h)
            grad.setColorAt(0.0, QColor(59, 130, 246, 120))
            grad.setColorAt(1.0, QColor(59, 130, 246, 10))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(grad))
            painter.drawPath(path)

            # Sparkline stroke
            pen = QPen(QColor(96, 165, 250), 1.5)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            for i in range(len(pts) - 1):
                painter.drawLine(pts[i], pts[i + 1])

        # Current t/s label overlay
        latest_tps = samples[-1] if samples else 0.0
        painter.setFont(QFont("Segoe UI", 7, QFont.Weight.Bold))
        painter.setPen(QPen(QColor(241, 245, 249)))
        painter.drawText(
            QRectF(spark_x + 2.0, spark_y + 1.0, spark_w - 4.0, spark_h),
            int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop),
            f"{latest_tps:.1f} t/s",
        )

        # Divider line
        div1_x = spark_x + spark_w + 6.0
        painter.setPen(QPen(QColor(51, 65, 85, 180), 1))
        painter.drawLine(int(div1_x), 4, int(div1_x), int(h - 4))

        # ── 2. VRAM Progress Bar (center) ──
        vram_x = div1_x + 6.0
        vram_w = max(50.0, (w - vram_x - 70.0))
        bar_h = 7.0
        bar_y = (h - bar_h) / 2.0

        # Bar background
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(QColor(30, 41, 59)))
        painter.drawRoundedRect(QRectF(vram_x, bar_y, vram_w, bar_h), 3.0, 3.0)

        # Bar fill
        vram_pct = (
            (self._vram_used_gb / self._vram_total_gb)
            if self._vram_total_gb > 0
            else 0.0
        )
        fill_w = max(0.0, min(vram_w, vram_w * vram_pct))
        if fill_w > 0:
            if vram_pct > 0.90:
                bar_color = QColor(239, 68, 68)  # Crimson
            elif vram_pct > 0.70:
                bar_color = QColor(245, 158, 11)  # Amber
            else:
                bar_color = QColor(16, 185, 129)  # Emerald
            painter.setBrush(QBrush(bar_color))
            painter.drawRoundedRect(QRectF(vram_x, bar_y, fill_w, bar_h), 3.0, 3.0)

        # VRAM text
        painter.setFont(QFont("Segoe UI", 6, QFont.Weight.Bold))
        painter.setPen(QPen(QColor(203, 213, 225)))
        vram_str = (
            f"VRAM {self._vram_used_gb:.1f}G"
            if self._vram_total_gb <= 0
            else f"VRAM {self._vram_used_gb:.1f}/{self._vram_total_gb:.0f}G"
        )
        painter.drawText(
            QRectF(vram_x, 1.0, vram_w, bar_y),
            int(Qt.AlignmentFlag.AlignCenter | Qt.AlignmentFlag.AlignBottom),
            vram_str,
        )

        # Divider 2
        div2_x = vram_x + vram_w + 6.0
        painter.setPen(QPen(QColor(51, 65, 85, 180), 1))
        painter.drawLine(int(div2_x), 4, int(div2_x), int(h - 4))

        # ── 3. Speculative Drafting Badge (right) ──
        badge_x = div2_x + 6.0
        badge_w = w - badge_x - 4.0
        painter.setFont(QFont("Segoe UI", 6, QFont.Weight.Bold))
        if self._is_speculative:
            painter.setPen(QPen(QColor(167, 139, 250)))  # Violet
            badge_text = f"⚡ {self._draft_speedup:.1f}x"
        else:
            painter.setPen(QPen(QColor(148, 163, 184)))  # Slate
            badge_text = "⚡ Direct"

        painter.drawText(
            QRectF(badge_x, 1.0, badge_w, h - 2.0),
            int(Qt.AlignmentFlag.AlignCenter),
            badge_text,
        )
