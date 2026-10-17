"""tests/test_cli_session.py — Tests for CLI session persistence and ordering."""

import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

from cli import session


class TestCLISessionOrdering(unittest.TestCase):
    """Test session persistence, listing, favorite priority, and timestamp ordering."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="koker_test_sessions_")
        self.patcher = patch.object(session, "SESSIONS_DIR", self.temp_dir)
        self.patcher.start()
        session._ensure_dirs()

    def tearDown(self):
        self.patcher.stop()
        if os.path.exists(self.temp_dir):
            shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_list_sessions_orders_newest_first_and_favorites_priority(self):
        """Verify sessions are ordered with favorites first, then newest updated first."""
        # Create 4 sessions:
        # A: Non-favorite, older (2026-10-15)
        # B: Favorite, older (2026-10-16)
        # C: Non-favorite, newest (2026-10-17 12:00)
        # D: Favorite, newest (2026-10-17 14:00)

        session.save_session(name="Session_A", chat_history=[{"role": "user", "content": "hello A"}])
        session.save_session(name="Session_B", chat_history=[{"role": "user", "content": "hello B"}])
        session.save_session(name="Session_C", chat_history=[{"role": "user", "content": "hello C"}])
        session.save_session(name="Session_D", chat_history=[{"role": "user", "content": "hello D"}])

        # Manually set updated and favorite values for deterministic testing
        p_a = session._path_for("Session_A")
        p_b = session._path_for("Session_B")
        p_c = session._path_for("Session_C")
        p_d = session._path_for("Session_D")

        import json
        with open(p_a, "r+", encoding="utf-8") as f:
            d = json.load(f)
            d["updated"] = "2026-10-15 10:00:00"
            d["favorite"] = False
            f.seek(0)
            json.dump(d, f)
            f.truncate()

        with open(p_b, "r+", encoding="utf-8") as f:
            d = json.load(f)
            d["updated"] = "2026-10-16 10:00:00"
            d["favorite"] = True
            f.seek(0)
            json.dump(d, f)
            f.truncate()

        with open(p_c, "r+", encoding="utf-8") as f:
            d = json.load(f)
            d["updated"] = "2026-10-17 12:00:00"
            d["favorite"] = False
            f.seek(0)
            json.dump(d, f)
            f.truncate()

        with open(p_d, "r+", encoding="utf-8") as f:
            d = json.load(f)
            d["updated"] = "2026-10-17 14:00:00"
            d["favorite"] = True
            f.seek(0)
            json.dump(d, f)
            f.truncate()

        listed = session.list_sessions()
        names = [s["name"] for s in listed]

        # Expected:
        # 1. Session_D (favorite, newest: 2026-10-17 14:00)
        # 2. Session_B (favorite, older: 2026-10-16 10:00)
        # 3. Session_C (non-favorite, newest: 2026-10-17 12:00)
        # 4. Session_A (non-favorite, older: 2026-10-15 10:00)
        self.assertEqual(names, ["Session_D", "Session_B", "Session_C", "Session_A"])

        # get_last_session should return Session_D
        last = session.get_last_session()
        self.assertIsNotNone(last)
        self.assertEqual(last["name"], "Session_D")

        # get_last_n_sessions(2) should return top 2
        top2 = session.get_last_n_sessions(2)
        self.assertEqual([s["name"] for s in top2], ["Session_D", "Session_B"])


if __name__ == "__main__":
    unittest.main()
