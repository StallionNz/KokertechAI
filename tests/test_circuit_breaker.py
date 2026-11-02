"""tests/test_circuit_breaker.py — Unit tests for Persistent Circuit Breaker [ENH-33].

ANTI-FRAGILITY / REGRESSION GUARD (per KNOWLEDGE.md §12):
Covers ai_base.py:
1. In-memory circuit breaker behavior: failures threshold, tripping, cooldown, and recovery.
2. State persistence to disk: atomically saved state across restarts and re-instantiation.
3. Timestamp expiration: trips expired in the past auto-recover to closed state on startup.
4. Clean reset: reset() clears memory counts and deletes state file on disk.
5. Fail-soft resilience: handles corrupt or unreadable state files gracefully.
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
import unittest

from ai_base import CircuitBreaker


class TestCircuitBreakerInMemory(unittest.TestCase):
    """REGRESSION GUARD: In-memory circuit breaker operation."""

    def setUp(self) -> None:
        self.cb = CircuitBreaker(max_failures=3, reset_timeout=2.0)

    def test_initial_state_closed(self) -> None:
        self.assertTrue(self.cb.allow_request())
        self.assertFalse(self.cb.is_open)
        self.assertEqual(self.cb.remaining_cooldown(), 0.0)

    def test_trip_on_max_failures(self) -> None:
        self.cb.record_failure()
        self.cb.record_failure()
        self.assertTrue(self.cb.allow_request())
        self.assertFalse(self.cb.is_open)

        self.cb.record_failure()
        self.assertTrue(self.cb.is_open)
        self.assertFalse(self.cb.allow_request())
        self.assertGreater(self.cb.remaining_cooldown(), 0.0)

    def test_success_resets_failures(self) -> None:
        self.cb.record_failure()
        self.cb.record_failure()
        self.cb.record_success()
        self.assertEqual(self.cb._failures, 0)
        self.assertTrue(self.cb.allow_request())

    def test_recovery_after_timeout(self) -> None:
        cb = CircuitBreaker(max_failures=2, reset_timeout=0.1)
        cb.record_failure()
        cb.record_failure()
        self.assertTrue(cb.is_open)
        time.sleep(0.15)
        self.assertFalse(cb.is_open)
        self.assertTrue(cb.allow_request())


class TestCircuitBreakerPersistence(unittest.TestCase):
    """ANTI-FRAGILITY: [ENH-33] State file persistence across restarts."""

    def setUp(self) -> None:
        self.test_dir = tempfile.mkdtemp(prefix="cb_test_")
        self.state_file = os.path.join(self.test_dir, "circuit_breaker.json")

    def tearDown(self) -> None:
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_state_file_created_on_failure(self) -> None:
        cb = CircuitBreaker(max_failures=3, reset_timeout=10.0, state_file=self.state_file)
        self.assertFalse(os.path.exists(self.state_file))
        cb.record_failure()
        self.assertTrue(os.path.exists(self.state_file))

        with open(self.state_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data.get("failures"), 1)

    def test_state_restored_across_instances(self) -> None:
        cb1 = CircuitBreaker(max_failures=2, reset_timeout=30.0, state_file=self.state_file)
        cb1.record_failure()
        cb1.record_failure()
        self.assertTrue(cb1.is_open)

        # Simulate process restart by instantiating fresh instance
        cb2 = CircuitBreaker(max_failures=2, reset_timeout=30.0, state_file=self.state_file)
        self.assertTrue(cb2.is_open)
        self.assertFalse(cb2.allow_request())
        self.assertGreater(cb2.remaining_cooldown(), 0.0)

    def test_expired_state_clears_on_load(self) -> None:
        # Write state with failure timestamp 100 seconds ago
        payload = {
            "failures": 5,
            "last_failure_time": time.time() - 100.0,
            "is_open": True,
        }
        with open(self.state_file, "w", encoding="utf-8") as f:
            json.dump(payload, f)

        cb = CircuitBreaker(max_failures=3, reset_timeout=10.0, state_file=self.state_file)
        self.assertFalse(cb.is_open)
        self.assertTrue(cb.allow_request())
        self.assertEqual(cb.remaining_cooldown(), 0.0)

    def test_reset_removes_state_file(self) -> None:
        cb = CircuitBreaker(max_failures=2, reset_timeout=10.0, state_file=self.state_file)
        cb.record_failure()
        self.assertTrue(os.path.exists(self.state_file))
        cb.reset()
        self.assertFalse(os.path.exists(self.state_file))
        self.assertEqual(cb._failures, 0)

    def test_corrupt_state_file_fail_soft(self) -> None:
        with open(self.state_file, "w", encoding="utf-8") as f:
            f.write("NOT_VALID_JSON{{{")

        cb = CircuitBreaker(max_failures=3, reset_timeout=10.0, state_file=self.state_file)
        self.assertFalse(cb.is_open)
        self.assertTrue(cb.allow_request())


if __name__ == "__main__":
    unittest.main()
