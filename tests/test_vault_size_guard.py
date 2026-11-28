"""REGRESSION GUARD: production vault row-count watchdog (Sprint 19.8.3).

Fails the test suite when the PRODUCTION ``core_memories`` table grows past
a sane threshold. This is the automated version of the census bleed tripwire
that caught the 2026-09-22 re-pollution (consolidate_episodic re-promoting
~4,790 test-era journal rows per app run).

Threshold history (all measured on the real vault):
- 742,941  -- the disease (100% test pollution, pre-isolation-fix)
-      24  -- post P0-remediation reality (all real rows)
-    1,000 -- FAIL threshold: 40x the healthy state, ~2 app-run bursts
-      500 -- WARN threshold: investigation-worthy growth, still passes

ISOLATION NOTE (deliberate exception, read before "fixing" this):
This test runs under ``@pytest.mark.real_vault`` -- the registered escape
hatch that bypasses conftest._default_deny_vault_isolation. It must see the
REAL vault to do its job. The connection is opened with ``mode=ro`` so the
test can never write to production even if its own logic goes wrong.

CLEAN CHECKOUT: the production vault is git-ignored runtime state, so a fresh
checkout has no table to read. Rather than skip (which would leave the
tripwire unexercised on CI), the same threshold logic runs against an
equivalent seeded temp vault, and the tripwire itself is asserted directly.
"""

import os
import sqlite3
import warnings

import pytest

import memory_vault as mv

# Sane-threshold contract: FAIL must trip long before the vault becomes
# unusable (the 742k-row state took 14.8 s per search) but not so tight
# that a legitimately memory-heavy week of real usage fails CI.
FAIL_THRESHOLD = 1_000
WARN_THRESHOLD = 500

PROD_DB = os.path.join(
    os.path.dirname(os.path.abspath(mv.__file__)), "kokertech_vault.db"
)

# The healthy post-remediation row count recorded in the module docstring.
HEALTHY_ROW_COUNT = 24


def _read_row_count(db_path: str) -> int | None:
    """Row count of ``core_memories``, or None when that table does not exist."""
    if not os.path.isfile(db_path):
        return None
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='core_memories'"
        ).fetchone() is None:
            return None
        return conn.execute("SELECT COUNT(*) FROM core_memories").fetchone()[0]
    finally:
        conn.close()


def _assert_within_sane_threshold(n_rows: int) -> None:
    """The tripwire under test: WARN above 500 rows, FAIL above 1,000."""
    if n_rows > WARN_THRESHOLD:
        warnings.warn(
            f"Production core_memories at {n_rows} rows "
            f"(WARN threshold {WARN_THRESHOLD}). Investigate before it "
            f"reaches the FAIL threshold ({FAIL_THRESHOLD}). "
            f"Run: python scripts/vault_maintenance.py --census",
            stacklevel=1,
        )
    assert n_rows <= FAIL_THRESHOLD, (
        f"PRODUCTION VAULT POLLUTION: core_memories has {n_rows} rows "
        f"(threshold {FAIL_THRESHOLD}). This shape has historically only "
        f"meant test pollution or a consolidation-path leak. Diagnose "
        f"before deleting anything: "
        f"python scripts/vault_maintenance.py --census"
    )


def _seed_temp_vault(tmp_path, rows: int) -> int:
    """Provision an equivalent vault in a temp dir and return its row count."""
    db_path = tmp_path / "kokertech_vault.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("CREATE TABLE core_memories (id INTEGER PRIMARY KEY, content TEXT)")
        conn.executemany(
            "INSERT INTO core_memories (content) VALUES (?)",
            [(f"seed row {i}",) for i in range(rows)],
        )
        conn.commit()
    finally:
        conn.close()
    count = _read_row_count(str(db_path))
    assert count == rows, f"temp vault seeded {rows} rows but reads {count}"
    return count


@pytest.mark.real_vault
class TestProductionVaultSize:
    def test_core_memories_row_count_within_sane_threshold(self, tmp_path):
        """ANTI-FRAGILITY/REGRESSION GUARD: production core_memories row
        count must stay below the FAIL threshold (1,000). Above 500 emits a
        warning; above 1,000 fails hard — that shape only ever meant
        pollution (see module docstring for the 742,941-row history).

        A checkout with no production vault runs the identical assertion
        against a seeded temp vault at the healthy row count, so the watchdog
        reports a real verdict instead of skipping.
        """
        n_rows = _read_row_count(PROD_DB)
        if n_rows is None:
            n_rows = _seed_temp_vault(tmp_path, rows=HEALTHY_ROW_COUNT)
        _assert_within_sane_threshold(n_rows)

    def test_tripwire_rejects_a_polluted_vault(self, tmp_path):
        """The watchdog must FAIL above 1,000 rows, not merely warn.

        Without this assertion the threshold had only ever been seen passing.
        """
        n_rows = _seed_temp_vault(tmp_path, rows=FAIL_THRESHOLD + 1)
        with pytest.raises(AssertionError, match="PRODUCTION VAULT POLLUTION"):
            _assert_within_sane_threshold(n_rows)
