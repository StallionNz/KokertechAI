"""Unit tests for acoustic VAD pre-filter in wake_word.py [ENH-19]."""

import unittest
import numpy as np

import wake_word


class TestWakeWordVAD(unittest.TestCase):
    """Test zero-crossing rate and voice candidate detection."""

    def test_compute_zcr_empty_and_short(self):
        self.assertEqual(wake_word._compute_zcr(b""), 0.0)
        self.assertEqual(wake_word._compute_zcr(b"\x00\x00"), 0.0)
        self.assertEqual(wake_word._compute_zcr(None), 0.0)

    def test_compute_zcr_pure_voice_tone(self):
        # 300 Hz voice fundamental in 16 kHz audio (16,000 samples)
        t = np.arange(16000) / 16000.0
        voice = (np.sin(2 * np.pi * 300 * t) * 10000).astype(np.int16)
        zcr = wake_word._compute_zcr(voice.tobytes())
        # Expected: ~600 crossings / 16000 ~ 0.0375
        self.assertAlmostEqual(zcr, 0.0375, places=2)

    def test_compute_zcr_low_freq_rumble(self):
        # 20 Hz mechanical rumble in 16 kHz audio
        t = np.arange(16000) / 16000.0
        rumble = (np.sin(2 * np.pi * 20 * t) * 10000).astype(np.int16)
        zcr = wake_word._compute_zcr(rumble.tobytes())
        # Expected: ~40 crossings / 16000 ~ 0.0025 (< 0.010)
        self.assertLess(zcr, 0.010)

    def test_compute_zcr_white_noise(self):
        # High-frequency random noise
        np.random.seed(42)
        noise = np.random.randint(-15000, 15000, size=16000, dtype=np.int16)
        zcr = wake_word._compute_zcr(noise.tobytes())
        # Expected: ~0.50 (random signs)
        self.assertGreater(zcr, 0.45)

    def test_is_voice_candidate_silence_rejected(self):
        # Zero amplitude / near zero
        silence = np.zeros(16000, dtype=np.int16).tobytes()
        self.assertFalse(wake_word._is_voice_candidate(silence))

    def test_is_voice_candidate_low_rumble_rejected(self):
        # Loud 20 Hz fan hum (high RMS, but low ZCR)
        t = np.arange(16000) / 16000.0
        rumble = (np.sin(2 * np.pi * 20 * t) * 15000).astype(np.int16).tobytes()
        self.assertGreater(wake_word._compute_rms(rumble), 500)
        self.assertFalse(wake_word._is_voice_candidate(rumble))

    def test_is_voice_candidate_hiss_rejected(self):
        # Loud random hiss
        np.random.seed(42)
        noise = np.random.randint(-10000, 10000, size=16000, dtype=np.int16).tobytes()
        self.assertGreater(wake_word._compute_rms(noise), 500)
        self.assertFalse(wake_word._is_voice_candidate(noise, max_zcr=0.45))

    def test_is_voice_candidate_speech_accepted(self):
        # Simulated voiced speech (300 Hz fundamental + harmonics)
        t = np.arange(16000) / 16000.0
        voice = (np.sin(2 * np.pi * 300 * t) * 8000 + np.sin(2 * np.pi * 600 * t) * 4000).astype(np.int16).tobytes()
        self.assertTrue(wake_word._is_voice_candidate(voice))

    def test_is_voice_candidate_custom_thresholds(self):
        t = np.arange(16000) / 16000.0
        voice = (np.sin(2 * np.pi * 300 * t) * 500).astype(np.int16).tobytes()
        # min_rms=1000 should reject quiet speech
        self.assertFalse(wake_word._is_voice_candidate(voice, min_rms=1000.0))
        # min_rms=100 should accept
        self.assertTrue(wake_word._is_voice_candidate(voice, min_rms=100.0))
