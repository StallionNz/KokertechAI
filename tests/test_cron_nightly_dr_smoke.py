"""tests/test_cron_nightly_dr_smoke.py — Regression tests for DR scripts & dynamic workspace resolution."""

from __future__ import annotations

import hashlib
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import cron_nightly_dr_smoke as dr_smoke  # noqa: E402
import restore_session_chats_backup as restore_helper  # noqa: E402
import verify_snapshot_roundtrip as verifier  # noqa: E402

pytestmark = pytest.mark.usefixtures("qapp")


def _write_snapshot(snap_dir: Path, files: dict[str, bytes]) -> Path:
    snap_dir.mkdir(parents=True, exist_ok=True)
    lines = [
        "# Test manifest",
        "",
        "## File inventory (path | size_bytes | sha256)",
        "",
    ]
    for rel, data in files.items():
        (snap_dir / rel).write_bytes(data)
        sha = hashlib.sha256(data).hexdigest()
        lines.append(f"{rel.ljust(70)}  {len(data)}  {sha}")
    lines.append("")
    manifest = snap_dir / "manifest.txt"
    manifest.write_text("\n".join(lines), encoding="utf-8")
    return manifest


class TestDynamicProjectRootResolution:
    """REGRESSION GUARD: DR scripts resolve PROJECT_ROOT dynamically (no hardcoded C:\\KokertechAI)."""

    def test_dr_scripts_contain_no_hardcoded_workspace_paths(self):
        for rel in (
            "cron_nightly_dr_smoke.py",
            "cron_nightly_dr_smoke.bat",
            "install_nightly_dr_smoke_task.ps1",
            "restore_session_chats_backup.py",
            "backup_session_chats.py",
            "verify_snapshot_roundtrip.py",
        ):
            txt = (SCRIPTS_DIR / rel).read_text(encoding="utf-8", errors="replace")
            assert "C:\\KokertechAI" not in txt, f"Hardcoded C:\\KokertechAI found in {rel}"
            assert "C:\\Python314" not in txt, f"Hardcoded C:\\Python314 found in {rel}"

    def test_cron_smoke_uses_repo_root_and_respects_env_override(self, tmp_path):
        assert dr_smoke._PROJECT_ROOT == Path(__file__).resolve().parent.parent
        env = dict(os.environ, KOKERTECH_WORKSPACE_DIR=str(tmp_path))
        out = subprocess.check_output(
            [
                sys.executable,
                "-c",
                "import sys; sys.path.insert(0, 'scripts'); import cron_nightly_dr_smoke as m; print(m.PROJECT_ROOT)",
            ],
            cwd=str(dr_smoke._PROJECT_ROOT),
            env=env,
            text=True,
        ).strip()
        assert Path(out) == tmp_path


class TestVerifySnapshotRoundtripLatestDefault:
    """verify_snapshot_roundtrip.py defaults to --latest behavior when manifest arg omitted."""

    def test_default_resolves_latest_snapshot_when_no_manifest_passed(self, tmp_path):
        backups_dir = tmp_path / "Backups"
        _write_snapshot(backups_dir / "session_chats_20261101_010101", {"a.txt": b"old"})
        _write_snapshot(backups_dir / "session_chats_20261102_020202", {"b.txt": b"new"})

        with patch.object(verifier, "BACKUPS_DIR", backups_dir):
            rc = verifier.main(["--in-place"])
        assert rc == 0

    def test_default_exits_0_when_no_snapshots_exist(self, tmp_path, capsys):
        backups_dir = tmp_path / "Backups"
        backups_dir.mkdir()
        with patch.object(verifier, "BACKUPS_DIR", backups_dir):
            rc = verifier.main([])
        assert rc == 0
        assert "ROW-MISMATCH count: 0" in capsys.readouterr().out


class TestRestoreSqliteWalShmAndZeroFileGuard:
    """REGRESSION GUARD: SQLite restore cleans -wal/-shm sidecars and refuses silent zero-file apply."""

    def test_sqlite_restore_unlinks_stale_wal_and_shm_and_backs_them_up(self, tmp_path):
        snap = tmp_path / "snap"
        restored_db = snap / "kokertech_vault.db"
        snap.mkdir()
        with sqlite3.connect(restored_db) as conn:
            conn.execute("CREATE TABLE items (x TEXT)")
            conn.execute("INSERT INTO items VALUES ('restored')")
        db_bytes = restored_db.read_bytes()
        manifest = _write_snapshot(snap, {"kokertech_vault.db": db_bytes})

        target = tmp_path / "tgt"
        target.mkdir()
        tgt_db = target / "kokertech_vault.db"
        conn = sqlite3.connect(tgt_db)
        try:
            conn.execute("CREATE TABLE items (x TEXT)")
            conn.execute("INSERT INTO items VALUES ('corrupt_live')")
            conn.commit()
        finally:
            conn.close()
        # Simulate leftover WAL and SHM sidecars from a crashed live session
        (target / "kokertech_vault.db-wal").write_bytes(b"stale-wal")
        (target / "kokertech_vault.db-shm").write_bytes(b"stale-shm")

        rc = restore_helper.main(
            ["--apply", "--yes", "--backup-current", "--target", str(target), str(manifest)]
        )
        assert rc == 0
        assert not (target / "kokertech_vault.db-wal").exists()
        assert not (target / "kokertech_vault.db-shm").exists()
        assert list(target.glob("kokertech_vault.db.pre_restore_*"))
        conn_check = sqlite3.connect(tgt_db)
        try:
            rows = conn_check.execute("SELECT x FROM items").fetchall()
        finally:
            conn_check.close()
        assert rows == [("restored",)]

    def test_apply_returns_nonzero_when_existing_targets_skipped(self, tmp_path, capsys):
        snap = tmp_path / "snap"
        manifest = _write_snapshot(snap, {"app_settings.json": b'{"new": true}'})
        target = tmp_path / "tgt"
        target.mkdir()
        (target / "app_settings.json").write_bytes(b'{"old": true}')

        rc = restore_helper.main(["--apply", "--yes", "--target", str(target), str(manifest)])
        assert rc != 0
        assert (target / "app_settings.json").read_bytes() == b'{"old": true}'
        assert "0 files copied" in capsys.readouterr().err

        # Explicit --skip-existing allows zero-copy apply to exit 0
        rc_skip = restore_helper.main(
            ["--apply", "--yes", "--skip-existing", "--target", str(target), str(manifest)]
        )
        assert rc_skip == 0

    def test_apply_aborts_nonzero_on_corrupt_or_unsafe_without_allow_partial(self, tmp_path, capsys):
        snap = tmp_path / "snap"
        manifest = _write_snapshot(snap, {"good.json": b'{"ok": 1}', "bad.json": b'{"orig": 1}'})
        # Tamper with bad.json so SHA256 mismatches
        (snap / "bad.json").write_bytes(b'{"tampered": 2}')

        target = tmp_path / "tgt"
        target.mkdir()

        rc = restore_helper.main(["--apply", "--yes", "--target", str(target), str(manifest)])
        assert rc == 1
        assert not (target / "good.json").exists()
        assert "aborting restore" in capsys.readouterr().err

        # Explicit --allow-partial restores only valid entries
        rc_partial = restore_helper.main(
            ["--apply", "--yes", "--allow-partial", "--target", str(target), str(manifest)]
        )
        assert rc_partial == 0
        assert (target / "good.json").read_bytes() == b'{"ok": 1}'
        assert not (target / "bad.json").exists()

    def test_dr_batch_and_ps1_hardening_invariants(self):
        bat_text = (SCRIPTS_DIR / "cron_nightly_dr_smoke.bat").read_text(encoding="utf-8")
        assert "^|" not in bat_text
        assert "$env:KOKERTECH_ALERT_SLACK_WEBHOOK" in bat_text
        assert "$env:LOG_FILE" in bat_text
        assert "'%KOKERTECH_ALERT_SLACK_WEBHOOK%'" not in bat_text

        ps1_text = (SCRIPTS_DIR / "install_nightly_dr_smoke_task.ps1").read_text(encoding="utf-8")
        assert "'/RU', 'SYSTEM'" not in ps1_text
        assert "'/RL', 'HIGHEST'" not in ps1_text
        assert "setx.exe" not in ps1_text.lower()
        assert "[Environment]::SetEnvironmentVariable" in ps1_text
        assert "(was: $current)" not in ps1_text
        assert "(redacted)" in ps1_text


class TestCronNightlyDrSmokeMain:
    def test_verify_only_skips_cleanly_when_no_snapshots(self, tmp_path, capsys):
        backups_dir = tmp_path / "Backups"
        backups_dir.mkdir()
        with patch.object(dr_smoke, "BACKUPS_DIR", backups_dir):
            rc = dr_smoke.main_verify() if hasattr(dr_smoke, "main_verify") else None
            if rc is None:
                with patch("sys.argv", ["cron_nightly_dr_smoke.py", "--verify-only"]):
                    rc = dr_smoke.main()
        assert rc == 0
        assert "NIGHTLY DR SMOKE: PASS" in capsys.readouterr().out
