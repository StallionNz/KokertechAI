"""Unit tests for tabs/audio_waveform.py and [ENH-42] idle timer pause."""
import unittest

from PyQt6.QtWidgets import QApplication

# Ensure QApplication instance exists for QWidget tests
_app = QApplication.instance() or QApplication([])


class TestAudioWaveformIdleTimer(unittest.TestCase):
    """ANTI-FRAGILITY: [ENH-42] Pause waveform animation timer when idle."""

    def setUp(self):
        from tabs.audio_waveform import AudioWaveformWidget
        self.widget = AudioWaveformWidget()

    def tearDown(self):
        self.widget.deleteLater()

    def test_alias_equivalence(self):
        from tabs.audio_waveform import AudioWaveformWidget, AudioWaveformVisualizer
        self.assertIs(AudioWaveformVisualizer, AudioWaveformWidget)

    def test_initial_state_is_idle_and_timer_is_stopped(self):
        self.assertEqual(self.widget.state, self.widget.STATE_IDLE)
        self.assertFalse(self.widget.is_active())
        self.assertFalse(self.widget.is_playing())
        self.assertFalse(self.widget._timer.isActive())

    def test_start_recording_activates_timer(self):
        self.widget.start_recording()
        self.assertEqual(self.widget.state, self.widget.STATE_RECORDING)
        self.assertTrue(self.widget.is_active())
        self.assertTrue(self.widget.is_playing())
        self.assertTrue(self.widget._timer.isActive())

    def test_stop_recording_pauses_timer_and_resets_bars(self):
        self.widget.start_recording()
        self.assertTrue(self.widget._timer.isActive())

        self.widget.stop_recording()
        self.assertEqual(self.widget.state, self.widget.STATE_IDLE)
        self.assertFalse(self.widget.is_active())
        self.assertFalse(self.widget.is_playing())
        self.assertFalse(self.widget._timer.isActive())
        self.assertEqual(self.widget._bar_heights, [4.0] * self.widget._num_bars)

    def test_speaking_state_activates_and_deactivates_timer(self):
        self.widget.set_state(self.widget.STATE_SPEAKING)
        self.assertTrue(self.widget.is_active())
        self.assertTrue(self.widget._timer.isActive())

        self.widget.set_state(self.widget.STATE_IDLE)
        self.assertFalse(self.widget.is_active())
        self.assertFalse(self.widget._timer.isActive())

    def test_invalid_state_ignored(self):
        self.widget.set_state("invalid_state_name")
        self.assertEqual(self.widget.state, self.widget.STATE_IDLE)
        self.assertFalse(self.widget._timer.isActive())


if __name__ == "__main__":
    unittest.main()
