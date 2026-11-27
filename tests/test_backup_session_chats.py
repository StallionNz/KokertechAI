"""tests/test_backup_session_chats.py — Regression tests for scripts/backup_session_chats.py."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import backup_session_chats as backup_cli  # noqa: E402
import restore_session_chats_backup as restore_cli  # noqa: E402

pytestmark = pytest.mark.usefixtures("qapp")


class TestBackupSessionChats:
    def test_backup_respects_kokertech_workspace_dir(self, tmp_path):
        env = dict(os.environ, KOKERTECH_WORKSPACE_DIR=str(tmp_path))
        out = subprocess.check_output(
            [
                sys.executable,
                "-c",
                "import sys; sys.path.insert(0, 'scripts'); import backup_session_chats as b; print(b.PROJECT_ROOT); print(b.DEFAULT_BACKUP_ROOT)",
            ],
            cwd=str(Path(__file__).resolve().parent.parent),
            env=env,
            text=True,
        ).splitlines()
        assert Path(out[0]) == tmp_path
        assert Path(out[1]) == tmp_path / "Backups"

    def test_backup_and_manifest_roundtrip_with_sqlite_online_backup(self, tmp_path):
        src = tmp_path / "src"
        src.mkdir()
        (src / "app_settings.json").write_text('{"theme": "dark"}', encoding="utf-8")
        db_path = src / "kokertech_vault.db"
        conn = sqlite3.connect(db_path)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("CREATE TABLE notes (body TEXT)")
            conn.execute("INSERT INTO notes VALUES ('hello')")
            conn.commit()
        finally:
            conn.close()

        dst_root = tmp_path / "Backups"
        rc = backup_cli.main([
            "--source", str(src),
            "--target", str(dst_root),
            "--label", "session_chats_test",
            "--apply",
            "--yes",
        ])
        assert rc == 0

        manifest = dst_root / "session_chats_test" / "manifest.txt"
        assert manifest.is_file()
        rows, _skipped = restore_cli.parse_manifest(manifest.read_text(encoding="utf-8"))
        rels = {r[0] for r in rows}
        assert rels == {"app_settings.json", "kokertech_vault.db"}

        import verify_snapshot_roundtrip as verifier
        assert verifier.main(["--in-place", str(manifest)]) == 0

    def test_dry_run_writes_nothing(self, tmp_path):
        src = tmp_path / "src"
        src.mkdir()
        (src / "app_settings.json").write_text("{}", encoding="utf-8")
        dst_root = tmp_path / "Backups"
        rc = backup_cli.main([
            "--source", str(src),
            "--target", str(dst_root),
            "--label", "session_chats_dry",
        ])
        assert rc == 0
        assert not (dst_root / "session_chats_dry").exists()
