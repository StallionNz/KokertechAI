"""
Connection-pool tests for the modular vault package.

``vault/db.py`` has always had a pool (``_connection_pool``, ``_MAX_POOL_SIZE``,
``_conn_is_for_path``) and ``_return_conn`` to feed it, but 60 of the package's 61
call sites acquired connections as ``with closing(_get_conn()) as conn``.
``closing`` calls ``conn.close()`` on exit, so the connection could never
re-enter the pool: every call paid a fresh ``sqlite3.connect`` plus its three
PRAGMA round-trips, and the pool stayed empty forever.

These tests pin the pooled context manager (``vault.db.get_conn``) that replaced
that idiom, and they count real ``sqlite3.connect`` calls rather than timing
anything, so a change in machine speed cannot make them lie.

Every test runs against a temp database: ``vault.db.get_db_path`` is patched and
the pool is drained on entry and exit, so nothing here touches
``kokertech_vault.db`` and the temp file is not left locked on Windows.
"""
import contextlib
import os
import shutil
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import vault
import vault.db
import vault.journal

VAULT_DIR = Path(__file__).resolve().parent.parent / "vault"


@contextlib.contextmanager
def counted_connects():
    """Patch ``sqlite3.connect`` and yield the list of connections it creates.

    ``vault.db`` reaches the driver through the ``sqlite3`` module itself, so
    patching the module attribute is what the call sites actually see.
    """
    created = []
    real_connect = sqlite3.connect

    def counting_connect(*args, **kwargs):
        conn = real_connect(*args, **kwargs)
        created.append(conn)
        return conn

    with patch.object(sqlite3, "connect", side_effect=counting_connect):
        yield created


def live_pool_bypass_lines(path):
    """Return line numbers of real ``with closing(_get_conn())`` statements.

    Walks the AST so that prose -- module docstrings and comments quoting the
    old idiom to explain why it was wrong -- is never mistaken for a call site.
    """
    import ast

    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    hits = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.With):
            continue
        for item in node.items:
            call = item.context_expr
            if not isinstance(call, ast.Call):
                continue
            if getattr(call.func, "id", None) != "closing" or not call.args:
                continue
            inner = call.args[0]
            if isinstance(inner, ast.Call) and getattr(inner.func, "id", None) == "_get_conn":
                hits.append(node.lineno)
    return hits


class _TempVaultPoolTestCase(unittest.TestCase):
    """Base: point the pool at a temp database and drain it on the way out."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="koker_vault_pool_")
        self.db_path = os.path.join(self.tmpdir, "pool_test.db")

        self._path_patch = patch.object(vault.db, "get_db_path", return_value=self.db_path)
        self._path_patch.start()

        self._prev_initialized = vault.db.is_db_initialized()
        vault.db.set_db_initialized(False)

        # LIFO cleanup: drain the pool, then stop the patch, then delete the dir.
        # Draining first is what lets Windows remove the temp database file.
        self.addCleanup(shutil.rmtree, self.tmpdir, True)
        self.addCleanup(self._path_patch.stop)
        self.addCleanup(vault.db._clear_connection_pool)
        self.addCleanup(vault.db.set_db_initialized, self._prev_initialized)

        # No connection may survive into the counted region below, or a stale
        # one would be closed and replaced, inflating the connect count.
        vault.db._clear_connection_pool()


class TestVaultPoolReuse(_TempVaultPoolTestCase):
    """The pool must be reached, reused, and never bypassed."""

    def test_get_conn_reuses_one_connection(self):
        """REGRESSION GUARD for pooled reuse in ``get_conn`` (``vault/db.py``).

        ``get_conn`` must hand the connection back through ``_return_conn`` on
        exit so the next borrower gets the same live handle. Two hundred
        sequential blocks therefore cost exactly ONE ``sqlite3.connect``.

        The ``assertEqual(len(created), 1)`` fires if a refactor swaps the
        finally-block for ``conn.close()``, drops the ``_return_conn`` call, or
        reverts a call site to ``closing(_get_conn())``: the count becomes one
        connection per block.
        """
        with counted_connects() as created:
            handles = []
            for _ in range(200):
                with vault.db.get_conn() as conn:
                    conn.execute("SELECT 1").fetchall()
                    handles.append(conn)

        self.assertEqual(len(created), 1)
        self.assertTrue(all(h is handles[0] for h in handles))

    def test_closing_idiom_is_what_defeats_the_pool(self):
        """ANTI-FRAGILITY: the bypass this package was rewritten away from.

        Invariant: ``closing`` (stdlib ``contextlib``) calls ``conn.close()`` on
        exit, so a connection acquired that way can never re-enter
        ``_connection_pool``.

        This is the measurement behind ``get_conn``'s docstring: 50 blocks of the
        old idiom cost 50 connections and leave the pool empty, where 50 blocks
        of ``get_conn`` cost 1. It is the "before" half of the pair, kept so the
        guard's reason is executable rather than folklore.

        see ``test_get_conn_reuses_one_connection`` and
        ``test_no_module_bypasses_the_pool``.
        """
        with counted_connects() as created:
            for _ in range(50):
                with closing(vault.db._get_conn()) as conn:
                    conn.execute("SELECT 1").fetchall()

        self.assertEqual(len(created), 50)
        self.assertEqual(len(getattr(vault.db._connection_pool, "pool", [])), 0)

    def test_no_module_bypasses_the_pool(self):
        """REGRESSION GUARD for pool-bypass reintroduction across ``vault/*.py``.

        All 60 former call sites now use ``vault.db.get_conn``. A single
        reintroduced ``with closing(_get_conn()) as conn`` silently restores the
        old cost for that path, and no functional test would notice -- the query
        still returns the right rows, it just pays a new connection each time.

        The scan is AST-based, so docstrings that quote the retired idiom (as
        ``vault/db.py`` does, explaining it) are not reported as offenders.

        The ``assertEqual(offenders, {})`` fires if any module bypasses the pool
        again, naming the file and line.
        """
        offenders = {}
        for path in sorted(VAULT_DIR.glob("*.py")):
            hits = live_pool_bypass_lines(path)
            if hits:
                offenders[path.name] = hits
        self.assertEqual(offenders, {})

    def test_real_call_path_reuses_the_pool(self):
        """ANTI-FRAGILITY: a real consumer path reaches the pool, end to end.

        Invariant: ``with get_conn() as conn`` in
        ``vault.journal.get_recent_episodic``, whose sibling call
        ``ensure_tables_exist`` already returned its connection to the pool.

        Schema creation plus two read calls must cost exactly ONE connection,
        because the first borrower returns it and the two reads then share it.
        Under the retired ``closing(...)`` idiom the same sequence costs two:
        ``ensure_tables_exist`` was the one site that already returned its
        connection, the first read then closed that pooled handle, and the
        second read had to dial again. Measured, not inferred.

        see ``test_get_conn_reuses_one_connection`` and
        ``test_no_module_bypasses_the_pool``.
        """
        with counted_connects() as created:
            vault.db.ensure_tables_exist(force=True)
            first = vault.journal.get_recent_episodic(limit=1)
            second = vault.journal.get_recent_episodic(limit=1)

        self.assertEqual(len(created), 1)
        self.assertIsInstance(first, list)
        self.assertIsInstance(second, list)

    def test_vault_wal_checkpoint_on_close(self):
        """ANTI-FRAGILITY: _clear_connection_pool triggers TRUNCATE checkpoint when configured."""
        import config
        with patch.dict(config.CONFIG, {"vault_wal_checkpoint_on_close": True, "freeform_mode": True, "mock_mode": True}, clear=False):
            with patch("vault.db.checkpoint_wal") as mock_cp:
                vault.db._clear_connection_pool()
                mock_cp.assert_called_once_with(mode="TRUNCATE")


if __name__ == "__main__":
    unittest.main()
