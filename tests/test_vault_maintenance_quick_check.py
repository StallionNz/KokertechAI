"""
tests/test_vault_maintenance_quick_check.py

Tests --quick-check integrity verification in scripts/vault_maintenance.py (EXT-18).
"""

import sqlite3
import unittest
from scripts.vault_maintenance import quick_check


class TestVaultMaintenanceQuickCheck(unittest.TestCase):
    def test_quick_check_on_valid_in_memory_db(self):
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE test (id INTEGER PRIMARY KEY, name TEXT);")
        conn.execute("INSERT INTO test (name) VALUES ('alpha');")
        rc = quick_check(conn)
        self.assertEqual(rc, 0)
        conn.close()
