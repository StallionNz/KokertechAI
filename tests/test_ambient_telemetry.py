"""
tests/test_ambient_telemetry.py — Unit Tests for Ambient Telemetry & Audio Waveform Visualizers (Sprint 8).

Tests:
- TelemetrySparklineWidget: ring buffer, t/s samples, VRAM usage math, speculative decoding gauge, painting and reset.
- AudioWaveformWidget: state machine, organic pulse animation math, amplitude normalization, click toggle events, and painting.
- App Integration: verification of widget attributes on dashboard interface and waveform recording signals.
"""

from __future__ import annotations

import sys
import unittest
from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtGui import QMouseEvent, QPaintEvent, QRegion
from PyQt6.QtWidgets import QApplication

from tabs.audio_waveform import AudioWaveformWidget
from tabs.telemetry_sparkline import TelemetrySparklineWidget

app = QApplication.instance()
if app is None:
    app = QApplication(sys.argv)


class TestTelemetrySparklineWidget(unittest.TestCase):
    """Test suite for TelemetrySparklineWidget."""

    def setUp(self):
        self.widget = TelemetrySparklineWidget()

    def tearDown(self):
        self.widget.deleteLater()

    def test_initial_defaults(self):
        """Verify baseline values and sample buffer length."""
        self.assertEqual(len(self.widget._samples), 40)
        self.assertEqual(self.widget._vram_used_gb, 0.0)
        self.assertEqual(self.widget._vram_total_gb, 0.0)
        self.assertEqual(self.widget._draft_speedup, 1.0)
        self.assertFalse(self.widget._is_speculative)
        self.assertIn("Executive Telemetry Cockpit", self.widget.toolTip())

    def test_add_tps_sample(self):
        """Verify adding token generation velocity updates samples and tooltip."""
        self.widget.add_tps_sample(28.5)
        self.assertEqual(self.widget._samples[-1], 28.5)
        self.assertIn("28.5 tokens/sec", self.widget.toolTip())

        # Negative tps is clamped to 0.0 [ENH-43]
        self.widget.add_tps_sample(-5.0)
        self.assertEqual(self.widget._samples[-1], 0.0)

        # NaN, Inf, None and non-numeric inputs clamp safely to 0.0 [ENH-43]
        self.widget.add_tps_sample(float('nan'))
        self.assertEqual(self.widget._samples[-1], 0.0)
        self.widget.add_tps_sample(float('inf'))
        self.assertEqual(self.widget._samples[-1], 0.0)
        self.widget.add_tps_sample("invalid")
        self.assertEqual(self.widget._samples[-1], 0.0)

    def test_set_vram(self):
        """Verify setting VRAM in MB correctly calculates GB footprint."""
        self.widget.set_vram(4096, 8192)
        self.assertAlmostEqual(self.widget._vram_used_gb, 4.0, places=2)
        self.assertAlmostEqual(self.widget._vram_total_gb, 8.0, places=2)
        self.assertIn("4.0 / 8.0 GB (50%)", self.widget.toolTip())

    def test_set_draft_stats(self):
        """Verify speculative drafting speedup activates speculative badge."""
        self.widget.set_draft_stats(1.85, 78.4)
        self.assertEqual(self.widget._draft_speedup, 1.85)
        self.assertEqual(self.widget._draft_acceptance, 78.4)
        self.assertTrue(self.widget._is_speculative)
        self.assertIn("1.85x (78% accepted)", self.widget.toolTip())

        # Sub-1.01 speedup falls back to non-speculative mode
        self.widget.set_draft_stats(1.0, 0.0)
        self.assertFalse(self.widget._is_speculative)
        self.assertIn("Direct Single-Model", self.widget.toolTip())

    def test_set_vram_none_safe(self):
        """ANTI-FRAGILITY: VRAM probes returning None/non-numeric must not crash."""
        self.widget.set_vram(None, None)
        self.assertEqual(self.widget._vram_used_gb, 0.0)
        self.assertEqual(self.widget._vram_total_gb, 0.0)
        self.widget.set_vram(float('nan'), "unavailable")
        self.assertEqual(self.widget._vram_used_gb, 0.0)
        self.assertEqual(self.widget._vram_total_gb, 0.0)

    def test_set_draft_stats_none_safe(self):
        """ANTI-FRAGILITY: draft stats probes returning None/inf fall back to idle."""
        self.widget.set_draft_stats(None, None)
        self.assertEqual(self.widget._draft_speedup, 1.0)
        self.assertEqual(self.widget._draft_acceptance, 0.0)
        self.assertFalse(self.widget._is_speculative)
        self.widget.set_draft_stats(float('inf'), "n/a")
        self.assertEqual(self.widget._draft_speedup, 1.0)
        self.assertEqual(self.widget._draft_acceptance, 0.0)

    def test_reset(self):
        """Verify reset clears samples and restores baselines."""
        self.widget.add_tps_sample(35.0)
        self.widget.set_draft_stats(2.1, 85.0)
        self.assertTrue(self.widget._is_speculative)

        self.widget.reset()
        self.assertEqual(self.widget._draft_speedup, 1.0)
        self.assertFalse(self.widget._is_speculative)
        self.assertEqual(self.widget._samples[-1], 0.0)

    def test_paint_event_does_not_crash(self):
        """Verify paintEvent executes cleanly across sample and speculative states."""
        self.widget.resize(280, 28)
        self.widget.set_vram(3072, 6144)
        self.widget.add_tps_sample(18.2)
        self.widget.set_draft_stats(1.6, 72.0)

        # Trigger paint event directly
        event = QPaintEvent(QRegion(self.widget.rect()))
        self.widget.paintEvent(event)


class TestAudioWaveformWidget(unittest.TestCase):
    """Test suite for AudioWaveformWidget."""

    def setUp(self):
        self.waveform = AudioWaveformWidget(num_bars=7)

    def tearDown(self):
        self.waveform.deleteLater()

    def test_initial_state(self):
        """Verify initial idle state and bar count."""
        self.assertEqual(self.waveform.state, AudioWaveformWidget.STATE_IDLE)
        self.assertEqual(len(self.waveform._bar_heights), 7)
        self.assertEqual(self.waveform.cursor().shape(), Qt.CursorShape.PointingHandCursor)

    def test_state_transitions(self):
        """Verify valid and invalid state transitions."""
        self.waveform.set_state(AudioWaveformWidget.STATE_RECORDING)
        self.assertEqual(self.waveform.state, AudioWaveformWidget.STATE_RECORDING)

        self.waveform.set_state(AudioWaveformWidget.STATE_SPEAKING)
        self.assertEqual(self.waveform.state, AudioWaveformWidget.STATE_SPEAKING)

        # Invalid state is ignored
        self.waveform.set_state("unknown_state")
        self.assertEqual(self.waveform.state, AudioWaveformWidget.STATE_SPEAKING)

        self.waveform.stop_recording()
        self.assertEqual(self.waveform.state, AudioWaveformWidget.STATE_IDLE)

    def test_set_amplitude(self):
        """Verify amplitude is clamped between 0.0 and 1.0."""
        self.waveform.set_amplitude(0.75)
        self.assertEqual(self.waveform._amplitude, 0.75)

        self.waveform.set_amplitude(1.8)
        self.assertEqual(self.waveform._amplitude, 1.0)

        self.waveform.set_amplitude(-0.5)
        self.assertEqual(self.waveform._amplitude, 0.0)

    def test_advance_animation(self):
        """Verify animation step advances phase and mutates bar heights."""
        initial_heights = list(self.waveform._bar_heights)
        self.waveform.start_recording()
        self.waveform.set_amplitude(0.8)

        # Force run advance animation
        self.waveform._advance_animation()
        self.assertGreater(self.waveform._phase, 0.0)
        self.assertNotEqual(self.waveform._bar_heights, initial_heights)

    def test_mouse_press_toggles_recording(self):
        """Verify mouse click toggles state and emits recording_toggled signal."""
        toggled_states = []
        clicked_events = []
        self.waveform.recording_toggled.connect(toggled_states.append)
        self.waveform.clicked.connect(lambda: clicked_events.append(True))

        # Click to start recording
        click_event = QMouseEvent(
            QMouseEvent.Type.MouseButtonPress,
            QPointF(10.0, 10.0),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        self.waveform.mousePressEvent(click_event)
        self.assertEqual(self.waveform.state, AudioWaveformWidget.STATE_RECORDING)
        self.assertEqual(toggled_states, [True])
        self.assertEqual(len(clicked_events), 1)

        # Click to stop recording
        self.waveform.mousePressEvent(click_event)
        self.assertEqual(self.waveform.state, AudioWaveformWidget.STATE_IDLE)
        self.assertEqual(toggled_states, [True, False])
        self.assertEqual(len(clicked_events), 2)

    def test_paint_event_does_not_crash(self):
        """Verify paintEvent executes cleanly in idle, recording, and speaking states."""
        self.waveform.resize(80, 26)
        event = QPaintEvent(QRegion(self.waveform.rect()))

        for state in (
            AudioWaveformWidget.STATE_IDLE,
            AudioWaveformWidget.STATE_RECORDING,
            AudioWaveformWidget.STATE_SPEAKING,
        ):
            self.waveform.set_state(state)
            self.waveform.paintEvent(event)


if __name__ == "__main__":
    unittest.main()
