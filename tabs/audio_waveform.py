"""
tabs/audio_waveform.py — Fluid Audio Waveform Visualizer Widget.

Renders an animated multi-bar equalizer/waveform that reacts dynamically
to microphone recording volume, VAD voice input, and TTS playback.
"""

from __future__ import annotations

import math
from typing import Optional

from PyQt6.QtCore import QRectF, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QLinearGradient, QPainter, QPen
from PyQt6.QtWidgets import QWidget


class AudioWaveformWidget(QWidget):
    """Dynamic multi-bar audio waveform visualizer for push-to-talk and voice dictation."""

    recording_toggled = pyqtSignal(bool)
    clicked = pyqtSignal()

    STATE_IDLE = "idle"
    STATE_RECORDING = "recording"
    STATE_SPEAKING = "speaking"

    def __init__(self, parent: Optional[QWidget] = None, num_bars: int = 7):
        super().__init__(parent)
        self._num_bars = num_bars
        self._state = self.STATE_IDLE
        self._amplitude = 0.0
        self._phase = 0.0
        self._bar_heights = [4.0] * num_bars

        self.setMinimumSize(70, 26)
        self.setMaximumHeight(32)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("🎙️ Push-to-Talk Voice Visualizer — Hold or click to dictate")

        self._timer = QTimer(self)
        self._timer.setInterval(40)  # ~25 FPS
        self._timer.timeout.connect(self._advance_animation)
        # Timer remains paused in STATE_IDLE to eliminate background raster cycles [ENH-42]

    @property
    def state(self) -> str:
        return self._state

    def is_active(self) -> bool:
        """Return True if currently active (recording or speaking) [ENH-42]."""
        return self._state in (self.STATE_RECORDING, self.STATE_SPEAKING)

    def is_playing(self) -> bool:
        """Alias for is_active for audio playback monitoring [ENH-42]."""
        return self.is_active()

    def set_state(self, state: str):
        """Set visualizer state ('idle', 'recording', 'speaking') [ENH-42]."""
        if state not in (self.STATE_IDLE, self.STATE_RECORDING, self.STATE_SPEAKING):
            return
        self._state = state
        if state in (self.STATE_RECORDING, self.STATE_SPEAKING):
            if not self._timer.isActive():
                self._timer.start()
        else:
            # Idle: reset heights and pause timer to eliminate idle GPU raster cycles
            self._bar_heights = [4.0] * self._num_bars
            if self._timer.isActive():
                self._timer.stop()
        self.update()

    def set_amplitude(self, amp: float):
        """Feed live microphone RMS amplitude (0.0 to 1.0)."""
        self._amplitude = max(0.0, min(1.0, float(amp)))

    def start_recording(self):
        self.set_state(self.STATE_RECORDING)

    def stop_recording(self):
        self.set_state(self.STATE_IDLE)
        self._amplitude = 0.0

    def _advance_animation(self):
        if not self.isVisible() and self._state == self.STATE_IDLE:
            return  # Save CPU cycles when offscreen and idle

        self._phase += 0.25
        h_max = float(self.height() - 6)
        h_min = 4.0

        for i in range(self._num_bars):
            # Calculate organic pulsing waves
            offset = i * 0.8
            if self._state == self.STATE_RECORDING:
                wave = (math.sin(self._phase + offset) + 1.0) / 2.0
                dynamic = self._amplitude * 0.7 + wave * 0.3
                target = h_min + (h_max - h_min) * dynamic
            elif self._state == self.STATE_SPEAKING:
                wave = (math.sin(self._phase * 1.5 + offset) + 1.0) / 2.0
                target = h_min + (h_max - h_min) * (0.4 + wave * 0.5)
            else:
                # Idle resting pulse
                wave = (math.sin(self._phase * 0.5 + offset) + 1.0) / 2.0
                target = h_min + wave * 2.0

            # Smooth decay toward target height
            self._bar_heights[i] += (target - self._bar_heights[i]) * 0.35

        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
            if self._state == self.STATE_IDLE:
                self.start_recording()
                self.recording_toggled.emit(True)
            else:
                self.stop_recording()
                self.recording_toggled.emit(False)
            event.accept()
            return
        super().mousePressEvent(event)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        w = float(self.width())
        h = float(self.height())

        # Outer rounded pill container
        bg_rect = QRectF(0.0, 1.0, w, h - 2.0)
        if self._state == self.STATE_RECORDING:
            border_color = QColor(239, 68, 68, 180)  # Red pulse
            bg_color = QColor(40, 10, 15, 200)
        elif self._state == self.STATE_SPEAKING:
            border_color = QColor(16, 185, 129, 180)  # Green pulse
            bg_color = QColor(10, 35, 25, 200)
        else:
            border_color = QColor(51, 65, 85, 140)  # Slate
            bg_color = QColor(15, 23, 42, 180)

        painter.setPen(QPen(border_color, 1))
        painter.setBrush(QBrush(bg_color))
        painter.drawRoundedRect(bg_rect, 6.0, 6.0)

        # Equalizer bars
        padding = 8.0
        avail_w = w - (padding * 2.0)
        bar_w = max(3.0, (avail_w / float(self._num_bars)) - 3.0)
        step = avail_w / float(self._num_bars)

        for i in range(self._num_bars):
            bar_h = max(3.0, min(h - 6.0, self._bar_heights[i]))
            bx = padding + (i * step) + (step - bar_w) / 2.0
            by = (h - bar_h) / 2.0
            bar_rect = QRectF(bx, by, bar_w, bar_h)

            grad = QLinearGradient(bx, by, bx, by + bar_h)
            if self._state == self.STATE_RECORDING:
                grad.setColorAt(0.0, QColor(248, 113, 113))
                grad.setColorAt(1.0, QColor(220, 38, 38))
            elif self._state == self.STATE_SPEAKING:
                grad.setColorAt(0.0, QColor(52, 211, 153))
                grad.setColorAt(1.0, QColor(5, 150, 105))
            else:
                grad.setColorAt(0.0, QColor(148, 163, 184))
                grad.setColorAt(1.0, QColor(71, 85, 105))

            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(grad))
            painter.drawRoundedRect(bar_rect, 1.5, 1.5)


# Canonical alias for advisory and visualizer consumers [ENH-42]
AudioWaveformVisualizer = AudioWaveformWidget
