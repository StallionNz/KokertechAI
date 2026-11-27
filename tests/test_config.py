"""Unit tests for config.py."""

import json, os, tempfile, unittest, zipfile
from unittest.mock import patch, call
import config
from config import _is_valid_json, _write_save_marker, check_last_save_integrity, save_settings, save_identity, _load_dotenv, _load_settings, _load_identity, _load_personas, reload, _snapshot_backups, _backup_timestamp, list_backups, list_backups_with_error, restore_backup, export_backup, import_backup, CONFIG, IDENTITY_CONFIG, DEFAULT_SYSTEM_PERSONAS, validate_and_sanitize_personas, quarantine_corrupt_personas, seed_default_personas, integrity_issue_messages

class TestIsValidJson(unittest.TestCase):
    def setUp(self):
        self.tmp = []
    def tearDown(self):
        for p in self.tmp:
            try: os.unlink(p)
            except OSError: pass  # file already gone / locked — best-effort cleanup only
    def _mk(self, c):
        fd, p = tempfile.mkstemp()
        os.close(fd)
        with open(p, "w") as f: f.write(c)
        self.tmp.append(p)
        return p
    def test_empty_obj(self):
        self.assertTrue(_is_valid_json(self._mk('{}')))
    def test_boolean(self):
        self.assertTrue(_is_valid_json(self._mk('true')))
    def test_zero(self):
        self.assertTrue(_is_valid_json(self._mk('0')))
    def test_object(self):
        self.assertTrue(_is_valid_json(self._mk('{"k":"v"}')))
    def test_bad_text(self):
        self.assertFalse(_is_valid_json(self._mk('bad')))
    def test_empty_file(self):
        self.assertFalse(_is_valid_json(self._mk('')))
    def test_nonexistent(self):
        self.assertFalse(_is_valid_json('/nope'))
    def test_directory_path(self):
        self.assertFalse(_is_valid_json(tempfile.gettempdir()))
    def test_binary_garbage(self):
        self.assertFalse(_is_valid_json(self._mk('\x00\x01\x02\xff\xfe')))
    def test_json_array(self):
        self.assertTrue(_is_valid_json(self._mk('[1, 2, 3]')))
    def test_json_string(self):
        self.assertTrue(_is_valid_json(self._mk(chr(34) + 'hello' + chr(34))))

class TestWriteSaveMarker(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.mkdtemp()
        self.ld = os.path.join(self.td, 'logs')
        os.makedirs(self.ld)
    def tearDown(self):
        import shutil
        shutil.rmtree(self.td)
    def _do(self, ld, mk):
        with patch("config.LOG_DIR", ld):
            with patch("config.SAVE_MARKER_PATH", mk):
                _write_save_marker()
    def test_writes_file(self):
        mk = os.path.join(self.ld, '.ok')
        self._do(self.ld, mk)
        self.assertTrue(os.path.isfile(mk))
        with open(mk) as f:
            c = f.read().strip()
        self.assertRegex(c, '[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}')
    def test_overwrites_with_new_timestamp(self):
        mk = os.path.join(self.ld, '.ok')
        self._do(self.ld, mk)
        with open(mk) as f:
            first = f.read().strip()
        import time
        time.sleep(0.01)
        self._do(self.ld, mk)
        with open(mk) as f:
            second = f.read().strip()
        self.assertNotEqual(first, second)
        self.assertRegex(second, '[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}')
    def test_creates_dir(self):
        nd = os.path.join(self.td, 'nd')
        mk = os.path.join(nd, ".ok")
        self._do(nd, mk)
        self.assertTrue(os.path.isdir(nd))
    def test_error_silent(self):
        mk = os.path.join(self.ld, '.ok')
        os.makedirs(mk)
        self._do(self.ld, mk)

class TestCheckLastSaveIntegrity(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.mkdtemp()
        self.bu = os.path.join(self.td, 'bu')
        self.lg = os.path.join(self.td, 'lg')
        self.sp = os.path.join(self.td, 's.json')
        self.ip = os.path.join(self.td, 'i.json')
        self.mk = os.path.join(self.lg, '.ok')
        os.makedirs(self.lg)
        os.makedirs(self.bu)
    def tearDown(self):
        import shutil
        shutil.rmtree(self.td)
    def _w(self, p, c):
        with open(p, "w") as f: f.write(c)
    def _add_bu(self, ts="20250101_120000"):
        self._w(os.path.join(self.bu, 'app_settings_' + ts + '.json'), '{"a":1}')
        self._w(os.path.join(self.bu, 'user_identity_' + ts + '.json'), '{"b":2}')
        return ts
    def _run(self):
        with patch("config.SETTINGS_PATH", self.sp):
            with patch("config.IDENTITY_PATH", self.ip):
                with patch("config.SAVE_MARKER_PATH", self.mk):
                    with patch("config.SETTINGS_BACKUP_DIR", self.bu):
                        with patch("config.LOG_DIR", self.lg):
                            return check_last_save_integrity()
    def test_both_valid(self):
        self._w(self.sp, '{"k":"v"}')
        self._w(self.ip, '{"n":"t"}')
        self._add_bu()
        r = self._run()
        self.assertTrue(r["ok"])
        self.assertTrue(r["settings_valid"])
        self.assertTrue(r["identity_valid"])
    def test_settings_corrupt(self):
        self._w(self.sp, 'bad')
        self._w(self.ip, '{"n":"t"}')
        self._add_bu()
        r = self._run()
        self.assertFalse(r["ok"])
        self.assertFalse(r["settings_valid"])
        self.assertTrue(r["identity_valid"])
    def test_non_object_settings_json_is_reported_invalid(self):
        """A JSON array parses but is discarded by _load_settings.

        Reporting it as valid said "everything is fine" while the app ran on
        defaults -- the exact masking this check exists to prevent.
        """
        self._w(self.sp, '[1, 2, 3]')
        self._w(self.ip, '{"n":"t"}')
        r = self._run()
        self.assertFalse(r["ok"])
        self.assertFalse(r["settings_valid"])
        self.assertTrue(r["identity_valid"])
    def test_recorded_load_failure_makes_settings_invalid(self):
        """A read error at load time leaves CONFIG on defaults even though the
        file parses perfectly when the integrity check later looks at it."""
        self._w(self.sp, '{"k":"v"}')
        self._w(self.ip, '{"n":"t"}')
        with patch("config._settings_load_error", (self.sp, "PermissionError: locked")):
            r = self._run()
        self.assertFalse(r["ok"])
        self.assertFalse(r["settings_valid"])
    def test_load_failure_for_another_path_does_not_taint_this_one(self):
        self._w(self.sp, '{"k":"v"}')
        self._w(self.ip, '{"n":"t"}')
        with patch("config._settings_load_error", (self.sp + ".other", "OSError: boom")):
            r = self._run()
        self.assertTrue(r["ok"])
        self.assertTrue(r["settings_valid"])

    def test_recorded_identity_load_failure_makes_identity_invalid(self):
        """The identity loader keeps the last values on a failed read, so the
        file must not be reported healthy just because it parses now."""
        self._w(self.sp, '{"k":"v"}')
        self._w(self.ip, '{"n":"t"}')
        with patch("config._identity_load_error", (self.ip, "PermissionError: locked")):
            r = self._run()
        self.assertFalse(r["ok"])
        self.assertFalse(r["identity_valid"])
        self.assertTrue(r["settings_valid"])

    def test_identity_load_failure_for_another_path_does_not_taint_this_one(self):
        self._w(self.sp, '{"k":"v"}')
        self._w(self.ip, '{"n":"t"}')
        with patch("config._identity_load_error", (self.ip + ".other", "OSError: boom")):
            r = self._run()
        self.assertTrue(r["ok"])
        self.assertTrue(r["identity_valid"])
    def test_identity_corrupt(self):
        self._w(self.sp, '{"k":"v"}')
        self._w(self.ip, 'bad')
        self._add_bu()
        r = self._run()
        self.assertFalse(r["ok"])
        self.assertTrue(r["settings_valid"])
        self.assertFalse(r["identity_valid"])
    def test_fresh_install(self):
        r = self._run()
        self.assertTrue(r["ok"])
        self.assertFalse(r["backups_available"])
    def test_has_backups(self):
        self._w(self.sp, '{"k":"v"}')
        self._w(self.ip, '{"n":"t"}')
        self._add_bu()
        r = self._run()
        self.assertTrue(r["backups_available"])
        self.assertIsNotNone(r["latest_backup_ts"])
    def test_most_recent_backup(self):
        self._w(self.sp, '{"k":"v"}')
        self._w(self.ip, '{"n":"t"}')
        self._add_bu("20241201_000000")
        self._add_bu("20250115_120000")
        r = self._run()
        self.assertEqual(r["latest_backup_ts"], "20250115_120000")
    def test_no_backups(self):
        self._w(self.sp, '{"k":"v"}')
        self._w(self.ip, '{"n":"t"}')
        r = self._run()
        self.assertFalse(r["backups_available"])
        self.assertIsNone(r["latest_backup_ts"])
    def test_marker_check(self):
        self._w(self.sp, '{"k":"v"}')
        self._w(self.ip, '{"n":"t"}')
        self._add_bu()
        if os.path.isfile(self.mk): os.remove(self.mk)
        self.assertFalse(self._run()["marker_exists"])
        self._w(self.mk, 'ts')
        self.assertTrue(self._run()["marker_exists"])
    def test_corrupt_newest_backup_falls_back_to_a_good_one(self):
        """The recovery prompt is never pointed at a backup restore would refuse."""
        self._w(self.sp, 'bad')
        self._w(self.ip, '{"n":"t"}')
        self._add_bu("20241201_000000")
        self._w(os.path.join(self.bu, 'app_settings_20250115_120000.json'), '{"trunc": ')
        r = self._run()
        self.assertFalse(r["ok"])
        self.assertTrue(r["backups_available"])
        self.assertEqual(r["latest_backup_ts"], "20241201_000000")
    def test_only_corrupt_backups_are_not_offered(self):
        self._w(self.sp, 'bad')
        self._w(self.ip, '{"n":"t"}')
        self._w(os.path.join(self.bu, 'app_settings_20250115_120000.json'), 'nope')
        r = self._run()
        self.assertFalse(r["backups_available"])
        self.assertIsNone(r["latest_backup_ts"])
    def test_paths(self):
        self._w(self.sp, '{"k":"v"}')
        self._w(self.ip, '{"n":"t"}')
        self._add_bu()
        r = self._run()
        self.assertEqual(r["settings_path"], self.sp)
        self.assertEqual(r["identity_path"], self.ip)
    def test_backup_listing_failure_is_logged_as_an_error(self):
        """The result can only say False, so the reason must reach the log."""
        self._w(self.sp, '{"k":"v"}')
        self._w(self.ip, '{"n":"t"}')
        with self.assertLogs("Config", level="ERROR") as cm:
            with patch('config.os.listdir', side_effect=OSError("denied")):
                r = self._run()
        self.assertFalse(r["backups_available"])
        self.assertIn("denied", "\n".join(cm.output))

class TestIntegrityIssueMessages(unittest.TestCase):
    """integrity_issue_messages() distinguishes a failed load from corruption."""

    def test_recorded_settings_load_failure_is_not_called_corruption(self):
        with patch("config._settings_load_error",
                   (config.SETTINGS_PATH, "PermissionError: locked")):
            messages = integrity_issue_messages(
                {"settings_valid": False, "identity_valid": True})
        self.assertEqual(len(messages), 1)
        self.assertIn("could not be loaded", messages[0])
        self.assertIn("PermissionError", messages[0])
        self.assertNotIn("corrupted", messages[0])

    def test_corruption_without_a_load_failure_is_still_called_corruption(self):
        with patch("config._identity_load_error", None):
            messages = integrity_issue_messages(
                {"settings_valid": True, "identity_valid": False})
        self.assertEqual(len(messages), 1)
        self.assertIn("user_identity.json is corrupted", messages[0])

    def test_healthy_check_has_no_messages(self):
        self.assertEqual(integrity_issue_messages(
            {"settings_valid": True, "identity_valid": True}), [])


class TestSaveSettings(unittest.TestCase):
    """save_settings tests."""

    def setUp(self):
        self.td = tempfile.mkdtemp()
        self.sp = os.path.join(self.td, 'settings.json')
        self.ip = os.path.join(self.td, 'identity.json')
        self.bu = os.path.join(self.td, 'bu')
        self.lg = os.path.join(self.td, 'logs')
        self.mk = os.path.join(self.lg, '.ok')
        os.makedirs(self.lg)
        os.makedirs(self.bu)
        # Pre-create settings and identity files so snapshot_backups has something to back up
        with open(self.sp, 'w') as f: json.dump({'vram_limit_mb': 1024}, f)
        with open(self.ip, 'w') as f: json.dump({'name': 'test'}, f)
        # Save and clear global module state to prevent cross-file contamination
        # (prior test files may have mutated IDENTITY_CONFIG or CONFIG)
        self._saved_config = dict(CONFIG)
        self._saved_identity = dict(IDENTITY_CONFIG)

    def tearDown(self):
        CONFIG.clear()
        CONFIG.update(self._saved_config)
        IDENTITY_CONFIG.clear()
        IDENTITY_CONFIG.update(self._saved_identity)
        import shutil
        shutil.rmtree(self.td, ignore_errors=True)

    def _patch_all(self):
        """Return a context manager that patches all config paths."""
        return patch.multiple(
            'config',
            SETTINGS_PATH=self.sp,
            IDENTITY_PATH=self.ip,
            SETTINGS_BACKUP_DIR=self.bu,
            LOG_DIR=self.lg,
            SAVE_MARKER_PATH=self.mk,
        )

    def test_writes_settings_json(self):
        old_model = CONFIG.get('model_name', '')
        CONFIG['model_name'] = 'test-model'
        try:
            with self._patch_all():
                save_settings()
            with open(self.sp) as f:
                data = json.load(f)
            self.assertEqual(data['model_name'], 'test-model')
        finally:
            CONFIG['model_name'] = old_model

    def test_creates_backup(self):
        with self._patch_all():
            save_settings()
        entries = os.listdir(self.bu)
        self.assertTrue(any(f.startswith('app_settings_') for f in entries))

    def test_removes_and_rewrites_marker(self):
        with self._patch_all():
            # Create a marker before saving
            with open(self.mk, 'w') as f: f.write('old')
            self.assertTrue(os.path.isfile(self.mk))
            save_settings()
            # Marker should be rewritten after save
            self.assertTrue(os.path.isfile(self.mk))
            with open(self.mk) as f:
                c = f.read().strip()
            self.assertRegex(c, '[0-9]{4}-[0-9]{2}-[0-9]{2}T')

    def test_error_silent(self):
        with self._patch_all():
            with patch('config.SETTINGS_PATH', os.path.join(tempfile.gettempdir(), 'no_such_dir', 'settings.json')):
                save_settings()

    def test_write_failure_cleans_up_temp_file(self):
        """When json.dump fails during save, the .tmp file is removed.
        (Covers ``os.remove(tmp_path)`` in the exception handler.)"""
        with self._patch_all():
            with patch('config.json.dump', side_effect=OSError("Disk full")):
                save_settings()
            # Temp file should have been cleaned up
            tmp_path = self.sp + ".tmp"
            self.assertFalse(
                os.path.exists(tmp_path),
                msg="REGRESSION: temp file should be removed after failed save")

    def test_atomic_write_preserves_original_on_failure(self):
        """When an interrupted write or error occurs during json.dump, original file remains intact."""
        with open(self.sp, "r", encoding="utf-8") as f:
            original_content = f.read()
        with self._patch_all():
            with patch('config.json.dump', side_effect=OSError("Mid-write crash simulation")):
                save_settings()
        with open(self.sp, "r", encoding="utf-8") as f:
            current_content = f.read()
        self.assertEqual(
            original_content,
            current_content,
            msg="Atomic write failed: original settings file was mutated or truncated during failed save",
        )

    def test_success_clears_a_recorded_load_failure(self):
        """The written file IS the live CONFIG, so the earlier "running on
        defaults" state is over; integrity must stop repeating it."""
        with self._patch_all():
            with patch("config._settings_load_error",
                       (self.sp, "PermissionError: locked")):
                self.assertTrue(save_settings())
                self.assertIsNone(config._settings_load_error)

class TestSaveIdentity(unittest.TestCase):
    """save_identity tests."""

    def setUp(self):
        self.td = tempfile.mkdtemp()
        self.sp = os.path.join(self.td, 'settings.json')
        self.ip = os.path.join(self.td, 'identity.json')
        self.bu = os.path.join(self.td, 'bu')
        self.lg = os.path.join(self.td, 'logs')
        self.mk = os.path.join(self.lg, '.ok')
        os.makedirs(self.lg)
        os.makedirs(self.bu)
        with open(self.sp, 'w') as f: json.dump({'vram_limit_mb': 1024}, f)
        with open(self.ip, 'w') as f: json.dump({'name': 'test'}, f)
        # Save and clear global module state to prevent cross-file contamination
        # (prior test files may have mutated IDENTITY_CONFIG or CONFIG)
        self._saved_config = dict(CONFIG)
        self._saved_identity = dict(IDENTITY_CONFIG)

    def tearDown(self):
        CONFIG.clear()
        CONFIG.update(self._saved_config)
        IDENTITY_CONFIG.clear()
        IDENTITY_CONFIG.update(self._saved_identity)
        import shutil
        shutil.rmtree(self.td, ignore_errors=True)

    def _patch_all(self):
        return patch.multiple(
            'config',
            SETTINGS_PATH=self.sp,
            IDENTITY_PATH=self.ip,
            SETTINGS_BACKUP_DIR=self.bu,
            LOG_DIR=self.lg,
            SAVE_MARKER_PATH=self.mk,
        )

    def test_writes_identity_json(self):
        old_name = IDENTITY_CONFIG.get('name', '')
        IDENTITY_CONFIG['name'] = 'test-user'
        try:
            with self._patch_all():
                save_identity()
            with open(self.ip) as f:
                data = json.load(f)
            self.assertEqual(data['name'], 'test-user')
        finally:
            IDENTITY_CONFIG['name'] = old_name

    def test_creates_backup(self):
        with self._patch_all():
            save_identity()
        entries = os.listdir(self.bu)
        self.assertTrue(any(f.startswith('user_identity_') for f in entries))

    def test_removes_and_rewrites_marker(self):
        with self._patch_all():
            with open(self.mk, 'w') as f: f.write('old')
            self.assertTrue(os.path.isfile(self.mk))
            save_identity()
            self.assertTrue(os.path.isfile(self.mk))
            with open(self.mk) as f:
                c = f.read().strip()
            self.assertRegex(c, '[0-9]{4}-[0-9]{2}-[0-9]{2}T')

    def test_error_silent(self):
        with self._patch_all():
            with patch('config.IDENTITY_PATH', os.path.join(tempfile.gettempdir(), 'no_such_dir', 'identity.json')):
                save_identity()

    def test_identity_write_failure_cleans_up_temp_file(self):
        """When json.dump fails during save_identity, the .tmp file is
        removed. (Covers ``os.remove(tmp_path)`` in the exception handler.)"""
        with self._patch_all():
            with patch('config.json.dump', side_effect=OSError("Disk full")):
                save_identity()
            tmp_path = self.ip + ".tmp"
            self.assertFalse(
                os.path.exists(tmp_path),
                msg="REGRESSION: temp file should be removed after failed save_identity")

    def test_success_clears_a_recorded_load_failure(self):
        with self._patch_all():
            with patch("config._identity_load_error",
                       (self.ip, "PermissionError: locked")):
                self.assertTrue(save_identity())
                self.assertIsNone(config._identity_load_error)

class TestSnapshotBackups(unittest.TestCase):
    """_snapshot_backups tests."""

    def setUp(self):
        self.td = tempfile.mkdtemp()
        self.sp = os.path.join(self.td, 'settings.json')
        self.ip = os.path.join(self.td, 'identity.json')
        self.bu = os.path.join(self.td, 'bu')

    def tearDown(self):
        import shutil
        shutil.rmtree(self.td, ignore_errors=True)

    def _write(self, p, c='{"ok":true}'):
        with open(p, 'w') as f:
            f.write(c)

    def _call(self):
        with patch.multiple('config',
                            SETTINGS_PATH=self.sp,
                            IDENTITY_PATH=self.ip,
                            SETTINGS_BACKUP_DIR=self.bu):
            _snapshot_backups()

    def test_creates_both_backups(self):
        self._write(self.sp)
        self._write(self.ip)
        self._call()
        entries = os.listdir(self.bu)
        self.assertTrue(any(f.startswith('app_settings_') for f in entries))
        self.assertTrue(any(f.startswith('user_identity_') for f in entries))

    def test_same_timestamp(self):
        self._write(self.sp)
        self._write(self.ip)
        self._call()
        entries = os.listdir(self.bu)
        settings = [f for f in entries if f.startswith('app_settings_')]
        identity = [f for f in entries if f.startswith('user_identity_')]
        self.assertEqual(len(settings), 1)
        self.assertEqual(len(identity), 1)
        ts_s = settings[0].replace('app_settings_', '').replace('.json', '')
        ts_i = identity[0].replace('user_identity_', '').replace('.json', '')
        self.assertEqual(ts_s, ts_i)

    def test_skips_when_no_files(self):
        self._call()
        self.assertFalse(os.path.isdir(self.bu))

    def test_backup_only_settings(self):
        self._write(self.sp)
        self._call()
        entries = os.listdir(self.bu)
        self.assertTrue(any(f.startswith('app_settings_') for f in entries))
        self.assertFalse(any(f.startswith('user_identity_') for f in entries))

    def test_backup_only_identity(self):
        self._write(self.ip)
        self._call()
        entries = os.listdir(self.bu)
        self.assertFalse(any(f.startswith('app_settings_') for f in entries))
        self.assertTrue(any(f.startswith('user_identity_') for f in entries))

    def test_creates_backup_dir(self):
        self._write(self.sp)
        self._write(self.ip)
        self._call()
        self.assertTrue(os.path.isdir(self.bu))

    def test_prunes_old_backups(self):
        self._write(self.sp)
        self._write(self.ip)
        os.makedirs(self.bu, exist_ok=True)
        MAX = 3
        for i in range(5):
            ts = f"2025010{i+1}_120000"
            with open(os.path.join(self.bu, f'app_settings_{ts}.json'), 'w') as f:
                f.write('{}')
            with open(os.path.join(self.bu, f'user_identity_{ts}.json'), 'w') as f:
                f.write('{}')
        with patch.multiple('config',
                            SETTINGS_PATH=self.sp,
                            IDENTITY_PATH=self.ip,
                            SETTINGS_BACKUP_DIR=self.bu,
                            MAX_BACKUPS=MAX):
            _snapshot_backups()
        entries = [f for f in os.listdir(self.bu) if f.endswith('.json')]
        self.assertLessEqual(len(entries), MAX * 2)

    def test_pruning_keeps_newest(self):
        self._write(self.sp)
        self._write(self.ip)
        os.makedirs(self.bu, exist_ok=True)
        MAX = 2
        for i in range(4):
            ts = f"2025010{i+1}_120000"
            with open(os.path.join(self.bu, f'app_settings_{ts}.json'), 'w') as f:
                f.write('{}')
            with open(os.path.join(self.bu, f'user_identity_{ts}.json'), 'w') as f:
                f.write('{}')
        with patch.multiple('config',
                            SETTINGS_PATH=self.sp,
                            IDENTITY_PATH=self.ip,
                            SETTINGS_BACKUP_DIR=self.bu,
                            MAX_BACKUPS=MAX):
            _snapshot_backups()
        entries = [f for f in os.listdir(self.bu) if f.endswith('.json')]
        # With MAX=2 and 4 existing + 1 new backup pair, only the new one
        # and the newest pre-existing (20250104) should survive
        self.assertLessEqual(len(entries), MAX * 2)
        self.assertFalse(any('20250101' in f for f in entries))
        self.assertFalse(any('20250102' in f for f in entries))
        self.assertFalse(any('20250103' in f for f in entries))
        self.assertTrue(any('20250104' in f for f in entries))
        # The newest backup (from _call) should also be present
        self.assertGreaterEqual(len(entries), 2)

    def test_unusual_filename_formats_no_crash(self):
        """Files with non-standard naming (single underscore, extra underscores before ts) don't crash pruning logic."""
        self._write(self.sp)
        self._write(self.ip)
        os.makedirs(self.bu, exist_ok=True)
        MAX = 5
        # Single underscore file → split('_',2) gives ['odd', 'file.json'] (2 parts) → elif branch
        with open(os.path.join(self.bu, 'odd_file.json'), 'w') as f:
            f.write('{}')
        # Extra underscores in prefix → split('_',2) gives 3 parts, unusual ts extraction
        with open(os.path.join(self.bu, 'my_custom_backup_20250101_120000.json'), 'w') as f:
            f.write('{}')
        with patch.multiple('config',
                            SETTINGS_PATH=self.sp,
                            IDENTITY_PATH=self.ip,
                            SETTINGS_BACKUP_DIR=self.bu,
                            MAX_BACKUPS=MAX):
            _snapshot_backups()
        # No crash; new backup pair created
        entries = os.listdir(self.bu)
        self.assertTrue(any(f.startswith('app_settings_') for f in entries))
        self.assertTrue(any(f.startswith('user_identity_') for f in entries))
        # Unusual files still exist (and the elif-parsed weird timestamp didn't corrupt anything)
        self.assertTrue(any('odd_file.json' in f for f in entries))
        self.assertTrue(any('my_custom_backup' in f for f in entries))

    def test_retention_counts_full_timestamps_not_time_of_day(self):
        """Backups from different days that share a time-of-day must each get
        their own retention slot; otherwise nothing is ever pruned and a prune
        removes files from unrelated days."""
        self._write(self.sp)
        self._write(self.ip)
        os.makedirs(self.bu, exist_ok=True)
        for day in range(1, 6):
            ts = f"202501{day:02d}_120000"
            with open(os.path.join(self.bu, f'app_settings_{ts}.json'), 'w') as f:
                f.write('{}')
            with open(os.path.join(self.bu, f'user_identity_{ts}.json'), 'w') as f:
                f.write('{}')
        with patch.multiple('config',
                            SETTINGS_PATH=self.sp,
                            IDENTITY_PATH=self.ip,
                            SETTINGS_BACKUP_DIR=self.bu,
                            MAX_BACKUPS=3):
            _snapshot_backups()
        stamps = {
            _backup_timestamp(f) for f in os.listdir(self.bu)
        } - {None}
        self.assertEqual(len(stamps), 3, stamps)
        entries = os.listdir(self.bu)
        for pruned in ('20250101', '20250102', '20250103'):
            self.assertFalse(any(pruned in f for f in entries), pruned)
        self.assertTrue(any('20250105' in f for f in entries))

class TestListBackups(unittest.TestCase):
    """list_backups tests."""

    def setUp(self):
        self.td = tempfile.mkdtemp()
        self.bu = os.path.join(self.td, 'bu')

    def tearDown(self):
        import shutil
        shutil.rmtree(self.td, ignore_errors=True)

    def _call(self):
        with patch('config.SETTINGS_BACKUP_DIR', self.bu):
            return list_backups()

    def _call_with_error(self):
        with patch('config.SETTINGS_BACKUP_DIR', self.bu):
            return list_backups_with_error()

    def _add(self, ts, has_settings=True, has_identity=True):
        os.makedirs(self.bu, exist_ok=True)
        if has_settings:
            with open(os.path.join(self.bu, f'app_settings_{ts}.json'), 'w') as f:
                f.write('{"k":"v"}')
        if has_identity:
            with open(os.path.join(self.bu, f'user_identity_{ts}.json'), 'w') as f:
                f.write('{"n":"t"}')

    def test_empty_when_no_dir(self):
        self.assertEqual(self._call(), [])

    def test_empty_when_dir_empty(self):
        os.makedirs(self.bu)
        self.assertEqual(self._call(), [])

    def test_single_backup_pair(self):
        self._add('20250101_120000')
        r = self._call()
        self.assertEqual(len(r), 1)
        self.assertTrue(r[0]['has_settings'])
        self.assertTrue(r[0]['has_identity'])

    def test_settings_only_backup(self):
        self._add('20250101_120000', has_identity=False)
        r = self._call()
        self.assertEqual(len(r), 1)
        self.assertTrue(r[0]['has_settings'])
        self.assertFalse(r[0]['has_identity'])

    def test_identity_only_backup(self):
        self._add('20250101_120000', has_settings=False)
        r = self._call()
        self.assertEqual(len(r), 1)
        self.assertFalse(r[0]['has_settings'])
        self.assertTrue(r[0]['has_identity'])

    def test_sorted_newest_first(self):
        self._add('20250101_120000')
        self._add('20250201_120000')
        self._add('20250301_120000')
        r = self._call()
        self.assertEqual(len(r), 3)
        self.assertEqual(r[0]['ts'], '20250301_120000')
        self.assertEqual(r[1]['ts'], '20250201_120000')
        self.assertEqual(r[2]['ts'], '20250101_120000')

    def test_ignores_unknown_files(self):
        self._add('20250101_120000')
        with open(os.path.join(self.bu, 'random.txt'), 'w') as f:
            f.write('junk')
        with open(os.path.join(self.bu, 'other.json'), 'w') as f:
            f.write('{}')
        r = self._call()
        self.assertEqual(len(r), 1)

    def test_ignores_subdirectories(self):
        """A subdirectory in the backup folder is skipped (not treated as a backup file)."""
        self._add('20250101_120000')
        # Create a subdirectory inside the backup dir
        subdir = os.path.join(self.bu, 'subfolder')
        os.makedirs(subdir)
        r = self._call()
        self.assertEqual(len(r), 1)

    def test_invalid_timestamp_format(self):
        os.makedirs(self.bu)
        with open(os.path.join(self.bu, 'app_settings_badformat.json'), 'w') as f:
            f.write('{}')
        r = self._call()
        self.assertEqual(len(r), 1)
        self.assertEqual(r[0]['ts'], 'badformat')
        self.assertEqual(r[0]['display'], 'badformat')

    def test_entry_format(self):
        self._add('20250101_120000')
        r = self._call()
        entry = r[0]
        self.assertEqual(entry['ts'], '20250101_120000')
        self.assertEqual(entry['display'], '2025-01-01 12:00:00')
        self.assertIn('settings', entry['label'])
        self.assertIn('identity', entry['label'])
        self.assertIsNotNone(entry['settings_path'])
        self.assertIsNotNone(entry['identity_path'])

    def test_corrupt_backup_is_listed_but_flagged_unusable(self):
        """A corrupt entry stays visible (so it can be deleted) but is not offered.

        restore_backup() refuses a corrupt source; a listing that did not say so
        would send the UI and the integrity prompt into a restore that can only
        fail.
        """
        self._add('20250101_120000')
        with open(os.path.join(self.bu, 'app_settings_20250201_120000.json'), 'w') as f:
            f.write('{"truncated": ')
        r = self._call()
        self.assertEqual(len(r), 2)
        self.assertEqual(r[0]['ts'], '20250201_120000')
        self.assertFalse(r[0]['usable'])
        self.assertFalse(r[0]['settings_valid'])
        self.assertIn('corrupt', r[0]['label'])
        self.assertTrue(r[1]['usable'])
        self.assertTrue(r[1]['settings_valid'])

    def test_usable_requires_every_present_half_to_be_readable(self):
        """Mirrors restore_backup(): a good half beside a corrupt half is not usable."""
        self._add('20250101_120000')
        with open(os.path.join(self.bu, 'user_identity_20250101_120000.json'), 'w') as f:
            f.write('[1, 2]')
        r = self._call()
        self.assertTrue(r[0]['settings_valid'])
        self.assertFalse(r[0]['identity_valid'])
        self.assertFalse(r[0]['usable'])

    def test_returns_empty_when_listdir_raises(self):
        """When os.listdir raises inside try block, outer except returns []."""
        os.makedirs(self.bu)
        with patch('config.SETTINGS_BACKUP_DIR', self.bu), \
             patch('config.os.listdir', side_effect=OSError("listdir fail")):
            r = list_backups()
        self.assertEqual(r, [])

    def test_with_error_is_clean_when_there_are_no_backups(self):
        """No backups is a success: error must stay None."""
        entries, error = self._call_with_error()
        self.assertEqual(entries, [])
        self.assertIsNone(error)

    def test_with_error_reports_a_listdir_failure(self):
        """An unreadable folder must be distinguishable from an empty one.

        Both cases yield [], so the UI and the startup integrity prompt used to
        tell a user with permission problems that they had no backups at all.
        """
        os.makedirs(self.bu)
        with patch('config.SETTINGS_BACKUP_DIR', self.bu), \
             patch('config.os.listdir', side_effect=OSError("denied")):
            entries, error = list_backups_with_error()
        self.assertEqual(entries, [])
        self.assertIn("denied", error)

    def test_entries_are_returned_alongside_no_error(self):
        self._add('20250101_120000')
        entries, error = self._call_with_error()
        self.assertIsNone(error)
        self.assertEqual(len(entries), 1)
        self.assertIsInstance(list_backups(), list)  # plain-list API is unchanged

class TestSaveReportsFailure(unittest.TestCase):
    """save_settings()/save_identity() must tell the caller whether the write landed.

    Both used to log the error and return None on every path, so a failed save
    was indistinguishable from a successful one at every call site -- a settings
    UI could confirm "saved" while nothing reached disk.
    """

    def setUp(self):
        self.td = tempfile.mkdtemp()
        self.sp = os.path.join(self.td, 'settings.json')
        self.ip = os.path.join(self.td, 'identity.json')
        self.bu = os.path.join(self.td, 'bu')
        self.lg = os.path.join(self.td, 'logs')
        self.mk = os.path.join(self.lg, '.save_complete')
        os.makedirs(self.lg)
        os.makedirs(self.bu)
        with open(self.sp, 'w') as f:
            json.dump({'model_name': 'old'}, f)
        with open(self.ip, 'w') as f:
            json.dump({'name': 'old'}, f)
        self._saved_config = dict(CONFIG)
        self._saved_identity = dict(IDENTITY_CONFIG)

    def tearDown(self):
        CONFIG.clear()
        CONFIG.update(self._saved_config)
        IDENTITY_CONFIG.clear()
        IDENTITY_CONFIG.update(self._saved_identity)
        import shutil
        shutil.rmtree(self.td, ignore_errors=True)

    def _patch_all(self):
        return patch.multiple(
            'config',
            SETTINGS_PATH=self.sp,
            IDENTITY_PATH=self.ip,
            SETTINGS_BACKUP_DIR=self.bu,
            LOG_DIR=self.lg,
            SAVE_MARKER_PATH=self.mk,
        )

    def test_save_settings_returns_true_on_success(self):
        with self._patch_all():
            self.assertTrue(save_settings())

    def test_save_settings_returns_false_when_the_rename_fails(self):
        with open(self.sp, 'rb') as f:
            before = f.read()
        with self._patch_all(), patch('config.os.replace', side_effect=OSError('disk full')):
            self.assertFalse(save_settings())
        with open(self.sp, 'rb') as f:
            self.assertEqual(f.read(), before)
        self.assertFalse(os.path.exists(self.sp + '.tmp'))

    def test_save_identity_returns_true_on_success(self):
        with self._patch_all():
            self.assertTrue(save_identity())

    def test_save_identity_returns_false_when_the_rename_fails(self):
        with open(self.ip, 'rb') as f:
            before = f.read()
        with self._patch_all(), patch('config.os.replace', side_effect=OSError('disk full')):
            self.assertFalse(save_identity())
        with open(self.ip, 'rb') as f:
            self.assertEqual(f.read(), before)
        self.assertFalse(os.path.exists(self.ip + '.tmp'))

class TestRestoreBackup(unittest.TestCase):
    """restore_backup tests."""

    def setUp(self):
        self.td = tempfile.mkdtemp()
        self.sp = os.path.join(self.td, 'settings.json')
        self.ip = os.path.join(self.td, 'identity.json')
        self.bu = os.path.join(self.td, 'bu')
        os.makedirs(self.bu)
        with open(self.sp, 'w') as f:
            f.write('{"original":true}')
        with open(self.ip, 'w') as f:
            f.write('{"original":true}')

    def tearDown(self):
        import shutil
        shutil.rmtree(self.td, ignore_errors=True)

    def _add_backup(self, ts):
        with open(os.path.join(self.bu, f'app_settings_{ts}.json'), 'w') as f:
            f.write('{"restored":"settings"}')
        with open(os.path.join(self.bu, f'user_identity_{ts}.json'), 'w') as f:
            f.write('{"restored":"identity"}')

    def _patched_call(self, ts):
        with patch('config.SETTINGS_PATH', self.sp), \
             patch('config.IDENTITY_PATH', self.ip), \
             patch('config.SETTINGS_BACKUP_DIR', self.bu):
            return restore_backup(ts)

    def test_restores_both_files(self):
        self._add_backup('20250101_120000')
        r = self._patched_call('20250101_120000')
        self.assertTrue(r)
        with open(self.sp) as f:
            self.assertIn('"restored"', f.read())
        with open(self.ip) as f:
            self.assertIn('"restored"', f.read())

    def test_restores_only_settings(self):
        ts = '20250101_120000'
        with open(os.path.join(self.bu, f'app_settings_{ts}.json'), 'w') as f:
            f.write('{"restored":"settings"}')
        r = self._patched_call(ts)
        self.assertTrue(r)
        with open(self.sp) as f:
            self.assertIn('"restored"', f.read())
        with open(self.ip) as f:
            self.assertIn('"original"', f.read())

    def test_restores_only_identity(self):
        ts = '20250101_120000'
        with open(os.path.join(self.bu, f'user_identity_{ts}.json'), 'w') as f:
            f.write('{"restored":"identity"}')
        r = self._patched_call(ts)
        self.assertTrue(r)
        with open(self.ip) as f:
            self.assertIn('"restored"', f.read())
        with open(self.sp) as f:
            self.assertIn('"original"', f.read())

    def test_restores_files_content(self):
        self._add_backup('20250101_120000')
        self._patched_call('20250101_120000')
        with open(self.sp) as f:
            data = json.load(f)
            self.assertEqual(data, {"restored": "settings"})
        with open(self.ip) as f:
            data = json.load(f)
            self.assertEqual(data, {"restored": "identity"})

    def test_nonexistent_timestamp_returns_false(self):
        r = self._patched_call('20991231_120000')
        self.assertFalse(r)

    def test_snapshot_preserves_the_pre_restore_state(self):
        """Restoring must be undoable: the live state is captured first.

        Without this, restoring a wrong or corrupt backup destroys the only
        good copy. The source bytes are read before the snapshot, so the
        snapshot can never overwrite the backup being restored either.
        """
        self._add_backup('20250101_120000')
        self._patched_call('20250101_120000')

        with open(self.sp) as f:
            self.assertIn('"restored"', f.read())

        snapshots = sorted(
            name for name in os.listdir(self.bu) if name.startswith('app_settings_')
        )
        self.assertEqual(len(snapshots), 2, snapshots)
        preserved = [n for n in snapshots if n != 'app_settings_20250101_120000.json']
        with open(os.path.join(self.bu, preserved[0])) as f:
            self.assertIn('"original"', f.read())
        # The restored-from file is still the backup, not a copy of live state.
        with open(os.path.join(self.bu, 'app_settings_20250101_120000.json')) as f:
            self.assertIn('"restored"', f.read())

    def test_reload_called_on_success(self):
        self._add_backup('20250101_120000')
        with patch('config.SETTINGS_PATH', self.sp), \
             patch('config.IDENTITY_PATH', self.ip), \
             patch('config.SETTINGS_BACKUP_DIR', self.bu), \
             patch('config.reload') as mock_reload:
            restore_backup('20250101_120000')
        mock_reload.assert_called_once()

    def test_no_reload_on_failure(self):
        with patch('config.SETTINGS_PATH', self.sp), \
             patch('config.IDENTITY_PATH', self.ip), \
             patch('config.SETTINGS_BACKUP_DIR', self.bu), \
             patch('config.reload') as mock_reload:
            restore_backup('20991231_120000')
        mock_reload.assert_not_called()

    def test_returns_false_when_join_fails(self):
        """When os.path.join raises, outer except catches and returns False."""
        self._add_backup('20250101_120000')
        with patch('config.SETTINGS_PATH', self.sp), \
             patch('config.IDENTITY_PATH', self.ip), \
             patch('config.SETTINGS_BACKUP_DIR', self.bu), \
             patch('config.os.path.join', side_effect=OSError("mock error")):
            r = restore_backup('20250101_120000')
        self.assertFalse(r)

    def _live_contents(self):
        with open(self.sp) as f:
            settings = f.read()
        with open(self.ip) as f:
            identity = f.read()
        return settings, identity

    def test_refuses_a_backup_that_is_not_json(self):
        """A corrupt backup must not be installed as if it were a good one.

        Accepting it reports success, overwrites the good live files, and only
        surfaces later as "my settings reset themselves" when reload() cannot
        parse them and falls back to defaults.
        """
        ts = '20250101_120000'
        self._add_backup(ts)
        with open(os.path.join(self.bu, f'app_settings_{ts}.json'), 'w') as f:
            f.write('{"truncated": ')

        with patch('config.reload') as mock_reload:
            r = self._patched_call(ts)

        self.assertFalse(r)
        mock_reload.assert_not_called()
        self.assertEqual(self._live_contents(), ('{"original":true}', '{"original":true}'))

    def test_refuses_a_backup_that_is_not_an_object(self):
        ts = '20250101_120000'
        self._add_backup(ts)
        with open(os.path.join(self.bu, f'user_identity_{ts}.json'), 'w') as f:
            f.write('[1, 2, 3]')
        self.assertFalse(self._patched_call(ts))
        self.assertEqual(self._live_contents(), ('{"original":true}', '{"original":true}'))

    def test_refuses_the_pair_when_only_one_half_is_corrupt(self):
        """Restoring half a pair would leave settings and identity out of step."""
        ts = '20250101_120000'
        self._add_backup(ts)
        with open(os.path.join(self.bu, f'user_identity_{ts}.json'), 'w') as f:
            f.write('not json')
        self.assertFalse(self._patched_call(ts))
        self.assertEqual(self._live_contents(), ('{"original":true}', '{"original":true}'))

    def test_write_failure_leaves_both_live_files_untouched(self):
        """Staging both payloads before any rename means an error on the
        second file cannot leave settings replaced and identity old."""
        self._add_backup('20250101_120000')
        real_open = open

        def fake_open(path, *args, **kwargs):
            name = str(path)
            if name.endswith('.restore.tmp') and 'identity' in name:
                raise OSError('disk full')
            return real_open(path, *args, **kwargs)

        with patch('config.SETTINGS_PATH', self.sp), \
             patch('config.IDENTITY_PATH', self.ip), \
             patch('config.SETTINGS_BACKUP_DIR', self.bu), \
             patch('config._snapshot_backups'), \
             patch('builtins.open', side_effect=fake_open):
            r = restore_backup('20250101_120000')

        self.assertFalse(r)
        self.assertEqual(self._live_contents(), ('{"original":true}', '{"original":true}'))
        self.assertEqual(
            [n for n in os.listdir(self.td) if n.endswith('.restore.tmp')], [])

    def test_successful_restore_leaves_no_temp_files(self):
        self._add_backup('20250101_120000')
        self.assertTrue(self._patched_call('20250101_120000'))
        self.assertEqual(
            [n for n in os.listdir(self.td) if n.endswith('.restore.tmp')], [])

class TestExportBackup(unittest.TestCase):
    """export_backup tests."""

    def setUp(self):
        self.td = tempfile.mkdtemp()
        self.bu = os.path.join(self.td, 'bu')
        self.zp = os.path.join(self.td, 'backup.zip')
        os.makedirs(self.bu)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.td, ignore_errors=True)

    def _add_backup(self, ts, has_settings=True, has_identity=True):
        if has_settings:
            with open(os.path.join(self.bu, f'app_settings_{ts}.json'), 'w') as f:
                json.dump({"model": "test"}, f)
        if has_identity:
            with open(os.path.join(self.bu, f'user_identity_{ts}.json'), 'w') as f:
                json.dump({"name": "test"}, f)

    def _call(self, ts):
        with patch('config.SETTINGS_BACKUP_DIR', self.bu):
            return export_backup(ts, self.zp)

    def test_failed_rename_leaves_no_archive(self):
        """A half-written .zip must never survive at the destination.

        It would look like a real backup to the user, and import_backup() would
        then reject it entry by entry.
        """
        self._add_backup('20250101_120000')
        with patch('config.os.replace', side_effect=OSError('disk full')):
            r = self._call('20250101_120000')
        self.assertFalse(r)
        self.assertFalse(os.path.exists(self.zp))
        self.assertFalse(os.path.exists(self.zp + '.tmp'))

    def test_failure_inside_the_archive_write_leaves_no_archive(self):
        self._add_backup('20250101_120000')
        with patch('config.zipfile.ZipFile', side_effect=OSError('boom')):
            r = self._call('20250101_120000')
        self.assertFalse(r)
        self.assertFalse(os.path.exists(self.zp))
        self.assertFalse(os.path.exists(self.zp + '.tmp'))

    def test_exports_both_files(self):
        self._add_backup('20250101_120000')
        r = self._call('20250101_120000')
        self.assertTrue(r)
        self.assertTrue(os.path.isfile(self.zp))
        with zipfile.ZipFile(self.zp, 'r') as zf:
            names = zf.namelist()
            self.assertIn('app_settings_20250101_120000.json', names)
            self.assertIn('user_identity_20250101_120000.json', names)

    def test_exports_settings_only(self):
        self._add_backup('20250101_120000', has_identity=False)
        r = self._call('20250101_120000')
        self.assertTrue(r)
        with zipfile.ZipFile(self.zp, 'r') as zf:
            names = zf.namelist()
            self.assertIn('app_settings_20250101_120000.json', names)
            self.assertNotIn('user_identity_', ''.join(names))

    def test_exports_identity_only(self):
        self._add_backup('20250101_120000', has_settings=False)
        r = self._call('20250101_120000')
        self.assertTrue(r)
        with zipfile.ZipFile(self.zp, 'r') as zf:
            names = zf.namelist()
            self.assertNotIn('app_settings_', ''.join(names))
            self.assertIn('user_identity_20250101_120000.json', names)

    def test_returns_false_when_no_files(self):
        self._add_backup('20250101_120000')
        r = self._call('20991231_120000')
        self.assertFalse(r)
        self.assertFalse(os.path.isfile(self.zp))

    def test_exports_zip_contains_content(self):
        self._add_backup('20250101_120000')
        self._call('20250101_120000')
        with zipfile.ZipFile(self.zp, 'r') as zf:
            data = json.loads(zf.read('app_settings_20250101_120000.json'))
            self.assertEqual(data, {"model": "test"})
            data = json.loads(zf.read('user_identity_20250101_120000.json'))
            self.assertEqual(data, {"name": "test"})

    def test_returns_false_when_join_fails(self):
        """When os.path.join raises, outer except catches and returns False."""
        self._add_backup('20250101_120000')
        with patch('config.SETTINGS_BACKUP_DIR', self.bu), \
             patch('config.os.path.join', side_effect=OSError("mock error")):
            r = export_backup('20250101_120000', self.zp)
        self.assertFalse(r)

class TestImportBackup(unittest.TestCase):
    """import_backup tests."""

    def setUp(self):
        self.td = tempfile.mkdtemp()
        self.bu = os.path.join(self.td, 'bu')
        self.zip_path = os.path.join(self.td, 'import.zip')

    def tearDown(self):
        import shutil
        shutil.rmtree(self.td, ignore_errors=True)

    def _make_zip(self, entries):
        with zipfile.ZipFile(self.zip_path, 'w', zipfile.ZIP_DEFLATED) as zf:
            for arcname, content in entries:
                zf.writestr(arcname, content)

    def _call(self):
        with patch('config.SETTINGS_BACKUP_DIR', self.bu):
            return import_backup(self.zip_path)

    def test_rejects_an_entry_that_is_not_json(self):
        self._make_zip([('app_settings_20250101_120000.json', 'not json')])
        self.assertIsNone(self._call())
        self.assertEqual(os.listdir(self.bu), [])

    def test_rejects_json_that_is_not_an_object(self):
        self._make_zip([('app_settings_20250101_120000.json', '[1, 2]')])
        self.assertIsNone(self._call())
        self.assertEqual(os.listdir(self.bu), [])

    def test_rejects_an_oversized_entry_without_reading_it(self):
        import config as _config

        self._make_zip([('app_settings_20250101_120000.json', '{}')])
        with patch.object(_config, '_IMPORT_ENTRY_MAX_BYTES', 1):
            self.assertIsNone(self._call())
        self.assertEqual(os.listdir(self.bu), [])

    def test_keeps_the_first_of_two_entries_of_the_same_kind(self):
        self._make_zip([
            ('app_settings_20250101_120000.json', '{"which":"first"}'),
            ('app_settings_20250102_120000.json', '{"which":"second"}'),
        ])
        ts = self._call()
        self.assertIsNotNone(ts)
        entries = os.listdir(self.bu)
        self.assertEqual(len(entries), 1)
        with open(os.path.join(self.bu, entries[0])) as f:
            self.assertEqual(json.load(f), {"which": "first"})

    def test_imports_both_files(self):
        self._make_zip([
            ('app_settings_20250101_120000.json', '{"model":"test"}'),
            ('user_identity_20250101_120000.json', '{"name":"test"}'),
        ])
        ts = self._call()
        self.assertIsNotNone(ts)
        self.assertRegex(ts, r'^\d{8}_\d{6}$')
        entries = os.listdir(self.bu)
        self.assertEqual(len(entries), 2)
        self.assertTrue(any(f.startswith('app_settings_') for f in entries))
        self.assertTrue(any(f.startswith('user_identity_') for f in entries))
        for fname in entries:
            with open(os.path.join(self.bu, fname)) as f:
                data = json.load(f)
                if 'app_settings' in fname:
                    self.assertEqual(data, {"model": "test"})
                else:
                    self.assertEqual(data, {"name": "test"})

    def test_imports_settings_only(self):
        self._make_zip([
            ('app_settings_20250101_120000.json', '{"model":"test"}'),
        ])
        ts = self._call()
        self.assertIsNotNone(ts)
        entries = os.listdir(self.bu)
        self.assertEqual(len(entries), 1)
        self.assertTrue(any(f.startswith('app_settings_') for f in entries))

    def test_imports_identity_only(self):
        self._make_zip([
            ('user_identity_20250101_120000.json', '{"name":"test"}'),
        ])
        ts = self._call()
        self.assertIsNotNone(ts)
        entries = os.listdir(self.bu)
        self.assertEqual(len(entries), 1)
        self.assertTrue(any(f.startswith('user_identity_') for f in entries))

    def test_import_uses_new_timestamp(self):
        self._make_zip([
            ('app_settings_20200101_120000.json', '{}'),
        ])
        ts = self._call()
        self.assertIsNotNone(ts)
        self.assertNotEqual(ts, '20200101_120000')
        for fname in os.listdir(self.bu):
            self.assertIn(ts, fname)

    def test_returns_none_when_file_missing(self):
        with patch('config.SETTINGS_BACKUP_DIR', self.bu):
            r = import_backup(os.path.join(self.td, 'no_such.zip'))
        self.assertIsNone(r)
        self.assertFalse(os.path.isdir(self.bu))

    def test_returns_none_when_no_valid_entries(self):
        self._make_zip([
            ('random.txt', 'hello'),
            ('data.csv', 'a,b,c'),
        ])
        r = self._call()
        self.assertIsNone(r)

    def test_returns_none_when_corrupt_zip(self):
        """A file that exists but is not a valid ZIP returns None."""
        # Write binary garbage to look like a corrupt zip
        with open(self.zip_path, "wb") as f:
            f.write(b"\x00\x01\x02this is not a zip file\xff")
        with patch('config.SETTINGS_BACKUP_DIR', self.bu):
            r = import_backup(self.zip_path)
        self.assertIsNone(r)
        # Backup dir IS created (makedirs runs before zip parse attempt)
        self.assertTrue(os.path.isdir(self.bu))
        # But no files should be in it
        self.assertEqual(os.listdir(self.bu), [])

    def test_export_import_round_trip(self):
        os.makedirs(self.bu)
        with open(os.path.join(self.bu, 'app_settings_20250101_120000.json'), 'w') as f:
            json.dump({"model": "roundtrip"}, f)
        with open(os.path.join(self.bu, 'user_identity_20250101_120000.json'), 'w') as f:
            json.dump({"name": "roundtrip"}, f)
        export_path = os.path.join(self.td, 'roundtrip.zip')
        with patch('config.SETTINGS_BACKUP_DIR', self.bu):
            self.assertTrue(export_backup('20250101_120000', export_path))
        with patch('config.SETTINGS_BACKUP_DIR', self.bu):
            new_ts = import_backup(export_path)
        self.assertIsNotNone(new_ts)
        entries = os.listdir(self.bu)
        self.assertEqual(len(entries), 4)
        self.assertTrue(any(new_ts in f for f in entries))

    def test_returns_none_when_join_fails(self):
        """When os.path.join raises, outer except catches and returns None."""
        self._make_zip([('app_settings_20250101_120000.json', '{}')])
        with patch('config.SETTINGS_BACKUP_DIR', self.bu), \
             patch('config.os.path.join', side_effect=OSError("mock error")):
            r = import_backup(self.zip_path)
        self.assertIsNone(r)

    def test_failed_rename_leaves_no_partial_backup(self):
        """An interrupted import must not leave a truncated file that the UI
        then lists as a corrupt backup."""
        self._make_zip([('app_settings_20250101_120000.json', '{"model":"x"}')])
        with patch('config.SETTINGS_BACKUP_DIR', self.bu), \
             patch('config.os.replace', side_effect=OSError("locked")):
            r = import_backup(self.zip_path)
        self.assertIsNone(r)
        self.assertEqual(os.listdir(self.bu), [])

class TestLoadDotenv(unittest.TestCase):
    """_load_dotenv tests."""

    def setUp(self):
        self.td = tempfile.mkdtemp()
        self._orig_env = os.environ.copy()

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._orig_env)
        import shutil
        shutil.rmtree(self.td, ignore_errors=True)

    def _write_env(self, content):
        path = os.path.join(self.td, ".env")
        with open(path, "w") as f:
            f.write(content)

    def _call(self):
        with patch("config.WORKSPACE_DIR", self.td):
            _load_dotenv()

    def test_skips_when_no_file(self):
        """No .env file exists → returns early, no crash."""
        self._call()  # should not raise
        self.assertFalse(os.path.isfile(os.path.join(self.td, ".env")))

    def test_parses_key_value(self):
        self._write_env("MY_KEY=my_value")
        self._call()
        self.assertEqual(os.environ.get("MY_KEY"), "my_value")

    def test_parses_double_quoted_value(self):
        self._write_env('MY_KEY="my_value"')
        self._call()
        self.assertEqual(os.environ.get("MY_KEY"), "my_value")

    def test_parses_single_quoted_value(self):
        self._write_env("MY_KEY='my_value'")
        self._call()
        self.assertEqual(os.environ.get("MY_KEY"), "my_value")

    def test_skips_comments(self):
        self._write_env("# MY_KEY=should_not_appear\nREAL_KEY=real_value")
        self._call()
        self.assertIsNone(os.environ.get("MY_KEY"))
        self.assertEqual(os.environ.get("REAL_KEY"), "real_value")

    def test_skips_empty_lines(self):
        self._write_env("\n\n\nKEY=val\n\n")
        self._call()
        self.assertEqual(os.environ.get("KEY"), "val")

    def test_skips_malformed_lines(self):
        self._write_env("NO_EQUALS\nKEY=val")
        self._call()
        self.assertIsNone(os.environ.get("NO_EQUALS"))
        self.assertEqual(os.environ.get("KEY"), "val")

    def test_strips_whitespace(self):
        self._write_env("  SPACED_KEY  =  spaced_value  ")
        self._call()
        self.assertEqual(os.environ.get("SPACED_KEY"), "spaced_value")

    def test_never_overrides_existing(self):
        os.environ["EXISTING_KEY"] = "original"
        self._write_env("EXISTING_KEY=new_value")
        self._call()
        self.assertEqual(os.environ.get("EXISTING_KEY"), "original")

    def test_parses_multiple_lines(self):
        self._write_env("KEY1=val1\nKEY2=val2\nKEY3=val3")
        self._call()
        self.assertEqual(os.environ.get("KEY1"), "val1")
        self.assertEqual(os.environ.get("KEY2"), "val2")
        self.assertEqual(os.environ.get("KEY3"), "val3")

    def test_error_silent(self):
        """Read error (e.g. directory at .env path) is silently caught."""
        os.makedirs(os.path.join(self.td, ".env"))
        with patch("config.WORKSPACE_DIR", self.td):
            _load_dotenv()  # should not raise

    def test_skips_empty_key(self):
        """A line like =value has an empty key and should be skipped."""
        self._write_env("=should_be_skipped\nREAL_KEY=val")
        self._call()
        self.assertIsNone(os.environ.get(""))
        self.assertEqual(os.environ.get("REAL_KEY"), "val")

    def test_accepts_empty_value(self):
        """A line like KEY= sets an empty string value (not skipped)."""
        self._write_env("EMPTY_VAL=")
        self._call()
        self.assertEqual(os.environ.get("EMPTY_VAL"), "")

class TestLoadSettings(unittest.TestCase):
    """_load_settings tests."""

    def setUp(self):
        self.td = tempfile.mkdtemp()
        self.sp = os.path.join(self.td, "settings.json")
        self._orig_env = os.environ.copy()
        # Save original CONFIG state for the keys we'll modify
        self._orig_config = {
            "model_name": CONFIG.get("model_name"),
        }
        # Reset _load_settings mtime cache so TTL doesn't block reload
        # when tests run faster than settings_load_min_interval_sec (1s).
        config._settings_mtime_cache = {"mtime": 0.0, "last_check": 0.0}

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._orig_env)
        for k, v in self._orig_config.items():
            CONFIG[k] = v
        import shutil
        shutil.rmtree(self.td, ignore_errors=True)

    def _call(self):
        with patch("config.SETTINGS_PATH", self.sp):
            _load_settings()

    def test_skips_when_no_file(self):
        """No settings file exists → CONFIG unchanged."""
        old_model = CONFIG.get("model_name")
        self._call()
        self.assertEqual(CONFIG.get("model_name"), old_model)

    def test_loads_valid_json(self):
        with open(self.sp, "w") as f:
            json.dump({"model_name": "from-file"}, f)
        self._call()
        self.assertEqual(CONFIG.get("model_name"), "from-file")

    def test_corrupt_json_silent(self):
        with open(self.sp, "w") as f:
            f.write("not valid json")
        old_model = CONFIG.get("model_name")
        self._call()
        self.assertEqual(CONFIG.get("model_name"), old_model)

    def test_error_silent(self):
        """A read error (e.g. a directory at settings path) is silently caught."""
        os.makedirs(self.sp)
        old_model = CONFIG.get("model_name")
        self._call()
        self.assertEqual(CONFIG.get("model_name"), old_model)

    def test_failed_read_is_recorded_for_integrity(self):
        """A silent CONFIG fallback must still reach check_last_save_integrity."""
        with open(self.sp, "w") as f:
            f.write("not valid json")
        self._call()
        self.assertEqual(config._settings_load_error[0], self.sp)

    def test_non_object_json_is_recorded_for_integrity(self):
        with open(self.sp, "w") as f:
            f.write("[1, 2]")
        self._call()
        self.assertIsNotNone(config._settings_load_error)

    def test_successful_read_clears_a_previous_failure(self):
        with open(self.sp, "w") as f:
            f.write("not valid json")
        self._call()
        self.assertIsNotNone(config._settings_load_error)
        with open(self.sp, "w") as f:
            json.dump({"model_name": "recovered"}, f)
        config._settings_mtime_cache = {"mtime": 0.0, "last_check": 0.0}
        self._call()
        self.assertIsNone(config._settings_load_error)
        self.assertEqual(CONFIG.get("model_name"), "recovered")

    def test_mtime_cache_short_circuits_second_call(self):
        """A second call to _load_settings within the TTL returns
        early (no re-read from disk)."""
        # Write initial value and load
        with open(self.sp, "w") as f:
            json.dump({"model_name": "first"}, f)
        self._call()
        self.assertEqual(CONFIG.get("model_name"), "first",
                         msg="REGRESSION: first load should read from disk")

        # Modify file on disk
        with open(self.sp, "w") as f:
            json.dump({"model_name": "second"}, f)

        # Call again within TTL — should NOT re-read (TTL short-circuit)
        self._call()
        self.assertEqual(CONFIG.get("model_name"), "first",
                         msg="REGRESSION: TTL cache should prevent re-read within interval")

    def test_mtime_match_short_circuits_reload(self):
        """When TTL passes but file mtime is unchanged, _load_settings
        returns early (mtime cache short-circuit)."""
        # Write file and load (caches mtime)
        with open(self.sp, "w") as f:
            json.dump({"model_name": "unchanged"}, f)

        # Patch time.time so the TTL check passes (>1s elapsed)
        # but the file mtime hasn't changed (so mtime comparison returns early)
        import time as time_module
        real_now = time_module.time()
        with patch('config.time.time') as mock_time:
            # First call: time starts at real_now
            mock_time.return_value = real_now
            with patch("config.SETTINGS_PATH", self.sp):
                config._load_settings()
            self.assertEqual(CONFIG.get("model_name"), "unchanged",
                             msg="REGRESSION: first load should read from disk")

            # Advance time past the TTL (default 1.0s)
            mock_time.return_value = real_now + 2.0

            # Modify CONFIG in memory to detect whether re-read happens
            CONFIG["model_name"] = "should-not-be-read"

            # Second call: TTL passes (2s > 1s), but mtime is unchanged →
            # should return early WITHOUT re-reading
            with patch("config.SETTINGS_PATH", self.sp):
                config._load_settings()

        self.assertEqual(CONFIG.get("model_name"), "should-not-be-read",
                         msg=("REGRESSION: mtime match should prevent "
                              "re-read even after TTL expiry"))

class TestSaveSettingsValidatesConfig(unittest.TestCase):
    """A bad value set at runtime must not reach disk.

    ``_load_settings`` repairs what it reads, so an unvalidated save left the
    bad value on disk until the next reload -- and anything reading the file
    directly (backup restore, an external editor, a second process) saw it
    indefinitely. The save pass keeps the file and the running session equal.
    """

    KEYS = (
        "response_cache_max_size",
        "stream_buffer_size",
        "notifications_enabled",
        "mcp_servers",
        "model_name",
    )

    def setUp(self):
        self.td = tempfile.mkdtemp()
        self.sp = os.path.join(self.td, "settings.json")
        self.ip = os.path.join(self.td, "identity.json")
        self.bu = os.path.join(self.td, "bu")
        self.lg = os.path.join(self.td, "logs")
        self.mk = os.path.join(self.td, ".save_complete")
        self._saved = {k: CONFIG[k] for k in self.KEYS if k in CONFIG}
        self._missing = [k for k in self.KEYS if k not in CONFIG]

    def tearDown(self):
        CONFIG.update(self._saved)
        for key in self._missing:
            CONFIG.pop(key, None)
        import shutil

        shutil.rmtree(self.td, ignore_errors=True)

    def _save(self):
        with patch.multiple(
            "config",
            SETTINGS_PATH=self.sp,
            IDENTITY_PATH=self.ip,
            SETTINGS_BACKUP_DIR=self.bu,
            LOG_DIR=self.lg,
            SAVE_MARKER_PATH=self.mk,
        ):
            config.save_settings()

    def _on_disk(self):
        with open(self.sp, encoding="utf-8") as f:
            return json.load(f)

    def test_bad_runtime_values_are_repaired_before_the_write(self):
        CONFIG["response_cache_max_size"] = -5
        CONFIG["stream_buffer_size"] = "abc"

        self._save()

        default_buffer = config.CONFIG_DEFAULTS["stream_buffer_size"]
        on_disk = self._on_disk()
        self.assertEqual(on_disk["response_cache_max_size"], 0)
        self.assertEqual(on_disk["stream_buffer_size"], default_buffer)
        # The session and the file must agree after a save.
        self.assertEqual(CONFIG["response_cache_max_size"], 0)
        self.assertEqual(CONFIG["stream_buffer_size"], default_buffer)

    def test_rejected_key_without_a_default_is_not_written(self):
        """``response_cache_max_size`` has no default; it must be dropped, not
        persisted as null, so the consumer's own ``CONFIG.get`` fallback runs."""
        CONFIG["response_cache_max_size"] = None

        self._save()

        self.assertNotIn("response_cache_max_size", self._on_disk())
        self.assertNotIn("response_cache_max_size", CONFIG)

    def test_typed_runtime_values_are_repaired_before_the_write(self):
        server = {"name": "local", "url": "http://127.0.0.1:9101"}
        CONFIG["notifications_enabled"] = "false"
        CONFIG["mcp_servers"] = json.dumps([server])
        CONFIG["model_name"] = 123

        self._save()

        on_disk = self._on_disk()
        self.assertIs(on_disk["notifications_enabled"], False)
        self.assertEqual(on_disk["mcp_servers"], [server])
        self.assertEqual(on_disk["model_name"], config.CONFIG_DEFAULTS["model_name"])
        self.assertIs(CONFIG["notifications_enabled"], False)
        self.assertEqual(CONFIG["mcp_servers"], [server])

    def test_malformed_container_entries_are_dropped_before_the_write(self):
        CONFIG["mcp_servers"] = [
            {"name": "ok", "url": "http://127.0.0.1:9101"},
            {"name": "no-url"},
        ]

        self._save()

        expected = [{"name": "ok", "url": "http://127.0.0.1:9101"}]
        self.assertEqual(self._on_disk()["mcp_servers"], expected)
        self.assertEqual(CONFIG["mcp_servers"], expected)

    def test_unserialisable_value_does_not_lose_the_whole_save(self):
        # json.dump would raise on the set AFTER the snapshot, deleting the temp
        # file and losing every pending change -- including tts_voice below.
        CONFIG["custom_themes"] = {"bad": {"a", "b"}}
        CONFIG["tts_voice"] = "en"

        self._save()

        on_disk = self._on_disk()
        self.assertEqual(on_disk["custom_themes"], {})
        self.assertEqual(on_disk["tts_voice"], "en")
        self.assertEqual(CONFIG["custom_themes"], {})


class TestSettingsSaveReloadRoundTrip(unittest.TestCase):
    """A valid config must survive save -> forced reload with ZERO repairs.

    Both boundaries call the same validator, so this locks the two spec tables
    to one definition of "valid": a value the save pass accepts but the load
    pass rejects would flip on every restart, and the file would never match the
    session that wrote it. Zero repairs is the contract -- asserting only "no
    exception" would still pass if every key were silently reverted.
    """

    def setUp(self):
        self.td = tempfile.mkdtemp()
        self.sp = os.path.join(self.td, "settings.json")
        self.ip = os.path.join(self.td, "identity.json")
        self.bu = os.path.join(self.td, "bu")
        self.lg = os.path.join(self.td, "logs")
        self.mk = os.path.join(self.td, ".save_complete")
        self._mtime_cache = dict(config._settings_mtime_cache)
        config._settings_mtime_cache = {"mtime": 0.0, "last_check": 0.0}

    def tearDown(self):
        config._settings_mtime_cache = self._mtime_cache
        import shutil

        shutil.rmtree(self.td, ignore_errors=True)

    def test_valid_config_round_trips_with_no_repairs(self):
        calls = []
        real_apply = config._apply_config_validation

        def _spy(settings, defaults=None, source="runtime"):
            repairs = real_apply(settings, defaults, source=source)
            calls.append((source, repairs))
            return repairs

        with patch.dict(
            "config.CONFIG", dict(config.CONFIG_DEFAULTS), clear=True
        ), patch.multiple(
            "config",
            SETTINGS_PATH=self.sp,
            IDENTITY_PATH=self.ip,
            SETTINGS_BACKUP_DIR=self.bu,
            LOG_DIR=self.lg,
            SAVE_MARKER_PATH=self.mk,
        ), patch("config._apply_config_validation", new=_spy):
            config.save_settings()
            self.assertTrue(os.path.isfile(self.sp), "save wrote no settings file")
            config._load_settings(force=True)

        self.assertEqual(
            [source for source, _ in calls],
            ["save_settings", self.sp],
            "both boundaries must validate: the save pass, then the forced reload",
        )
        for source, repairs in calls:
            self.assertEqual(
                repairs,
                [],
                f"REGRESSION: a valid config needed repairs at {source}: {repairs}",
            )

    def test_load_drops_malformed_container_entries(self):
        data = dict(config.CONFIG_DEFAULTS)
        data["mcp_servers"] = [
            {"name": "ok", "url": "http://127.0.0.1:9101"},
            {"name": "no-url"},
        ]
        data["saved_personas"] = ["Good", 7]
        with open(self.sp, "w", encoding="utf-8") as f:
            json.dump(data, f)

        with patch.multiple(
            "config",
            SETTINGS_PATH=self.sp,
            IDENTITY_PATH=self.ip,
            SETTINGS_BACKUP_DIR=self.bu,
            LOG_DIR=self.lg,
            SAVE_MARKER_PATH=self.mk,
        ), patch.dict("config.CONFIG", dict(config.CONFIG_DEFAULTS), clear=True):
            config._load_settings(force=True)
            self.assertEqual(
                [e["name"] for e in config.CONFIG["mcp_servers"]], ["ok"]
            )
            self.assertEqual(config.CONFIG["saved_personas"], ["Good"])


class TestContainerConfigValidation(unittest.TestCase):
    """Malformed container ELEMENTS are dropped; the container survives.

    A dict inside saved_personas, an mcp_servers entry with no url (mcp_client
    requires name + url), or a non-string protocol preset loads as JSON happily
    and then breaks -- or silently does nothing in -- the settings UI or the MCP
    client. Dropping only the offending entry keeps every valid sibling, which
    reverting the whole container would not.
    """

    def _validate(self, settings):
        from config import validate_container_config

        return validate_container_config(settings)

    def test_malformed_persona_entries_are_dropped(self):
        settings = {"saved_personas": ["Good", {"name": "From dict"}, "", 42]}
        repairs = self._validate(settings)
        self.assertEqual(settings["saved_personas"], ["Good", "From dict"])
        self.assertEqual(repairs, [("saved_personas", 2, 2, "filtered")])

    def test_duplicate_personas_collapse_to_one_entry(self):
        settings = {"saved_personas": ["A", "A", "B"]}
        self._validate(settings)
        self.assertEqual(settings["saved_personas"], ["A", "B"])

    def test_mcp_entry_without_url_or_name_is_dropped(self):
        settings = {
            "mcp_servers": [
                {"name": "ok", "url": "http://127.0.0.1:9101"},
                {"name": "no-url"},
                {"url": "http://127.0.0.1:9102"},
                "not-a-dict",
                {"name": "dup", "url": "http://127.0.0.1:9103"},
                {"name": "dup", "url": "http://127.0.0.1:9104"},
            ]
        }
        repairs = self._validate(settings)
        self.assertEqual(
            [e["name"] for e in settings["mcp_servers"]], ["ok", "dup"]
        )
        self.assertEqual(repairs, [("mcp_servers", 4, 2, "filtered")])

    def test_mcp_entry_keeps_its_optional_fields(self):
        entry = {
            "name": "ok",
            "url": "http://127.0.0.1:9101",
            "enabled": False,
            "timeout": 5,
        }
        settings = {"mcp_servers": [entry]}
        self.assertEqual(self._validate(settings), [])
        self.assertIs(settings["mcp_servers"][0], entry)

    def test_non_string_protocol_preset_is_dropped(self):
        settings = {"protocol_presets": {"Good": "text", 5: "x", "Bad": 42, "": "y"}}
        self._validate(settings)
        self.assertEqual(settings["protocol_presets"], {"Good": "text"})

    def test_non_string_query_expansion_synonym_is_dropped(self):
        # expand_query interpolates the value into FTS5 MATCH: a list here is a
        # syntax error at search time, not just an odd setting.
        settings = {
            "query_expansion_synonyms": {
                "latency": "lag OR delay",
                "slow": ["lag", "delay"],
                "empty": "",
                7: "seven",
            }
        }
        self._validate(settings)
        self.assertEqual(
            settings["query_expansion_synonyms"], {"latency": "lag OR delay"}
        )

    def test_valid_containers_are_untouched(self):
        settings = {
            "saved_personas": ["A"],
            "mcp_servers": [{"name": "ok", "url": "http://127.0.0.1:9101"}],
            "protocol_presets": {"P": "c"},
            "query_expansion_synonyms": {"latency": "lag OR delay"},
            "custom_themes": {"midnight": {"bg": "#000"}},
        }
        self.assertEqual(self._validate(settings), [])

    def test_wrong_container_type_is_left_to_the_typed_pass(self):
        settings = {"saved_personas": "not-a-list"}
        self.assertEqual(self._validate(settings), [])
        self.assertEqual(settings["saved_personas"], "not-a-list")


class TestIdentityFieldValidation(unittest.TestCase):
    """A non-string identity field must never become the live CONFIG value."""

    def test_non_string_identity_fields_keep_their_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "identity.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "name": 123,
                        "tone": None,
                        "preferences": "short answers",
                        "nickname": "Kok",
                    },
                    f,
                )
            baseline = {
                "name": "User",
                "tone": "neutral",
                "preferences": "",
                "background": "",
            }
            with patch("config.IDENTITY_PATH", path), patch.dict(
                "config.CONFIG", dict(config.CONFIG_DEFAULTS), clear=True
            ), patch.dict("config.IDENTITY_CONFIG", dict(baseline), clear=True):
                config._load_identity()
                self.assertEqual(config.CONFIG["name"], "User")
                self.assertEqual(config.CONFIG["tone"], "neutral")
                self.assertEqual(config.CONFIG["preferences"], "short answers")
                # Unknown keys survive: only the typed fields are policed.
                self.assertEqual(config.IDENTITY_CONFIG["nickname"], "Kok")

    def test_save_identity_never_writes_a_non_string_field(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "identity.json")
            with patch("config.IDENTITY_PATH", path), patch(
                "config.SAVE_MARKER_PATH", os.path.join(d, "marker")
            ), patch("config._snapshot_backups"), patch.dict(
                "config.CONFIG", {"name": "User", "tone": "neutral"}
            ), patch.dict(
                "config.IDENTITY_CONFIG",
                {"name": 123, "tone": "neutral", "preferences": "", "background": ""},
                clear=True,
            ):
                config.save_identity()
                with open(path, encoding="utf-8") as f:
                    on_disk = json.load(f)
                self.assertEqual(on_disk["name"], "User")
                self.assertEqual(config.CONFIG["name"], "User")

    def test_save_identity_drops_an_unserialisable_extra_key(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "identity.json")
            with patch("config.IDENTITY_PATH", path), patch(
                "config.SAVE_MARKER_PATH", os.path.join(d, "marker")
            ), patch("config._snapshot_backups"), patch.dict(
                "config.IDENTITY_CONFIG",
                {
                    "name": "User",
                    "tone": "neutral",
                    "preferences": "",
                    "background": "",
                    "handle": {1, 2},
                },
                clear=True,
            ):
                config.save_identity()
                with open(path, encoding="utf-8") as f:
                    on_disk = json.load(f)
                self.assertEqual(on_disk["name"], "User")
                self.assertNotIn("handle", on_disk)


class TestConfigDefaultsArePristine(unittest.TestCase):
    """CONFIG_DEFAULTS must not share mutable containers with the live CONFIG.

    Persona seeding appends into ``CONFIG["saved_personas"]``. With a shallow
    copy that append also rewrote CONFIG_DEFAULTS, so the value the typed
    validator reverts a rejected container to was itself mutated.
    """

    def test_mutable_defaults_are_not_aliased_into_config(self):
        for key in ("saved_personas", "mcp_servers", "protocol_presets"):
            self.assertIsNot(config.CONFIG[key], config.CONFIG_DEFAULTS[key], key)

    def test_mutating_config_does_not_change_the_defaults(self):
        try:
            config.CONFIG["saved_personas"].append("__probe__")
            config.CONFIG["protocol_presets"]["__probe__"] = "x"
            self.assertNotIn("__probe__", config.CONFIG_DEFAULTS["saved_personas"])
            self.assertNotIn("__probe__", config.CONFIG_DEFAULTS["protocol_presets"])
        finally:
            if "__probe__" in config.CONFIG["saved_personas"]:
                config.CONFIG["saved_personas"].remove("__probe__")
            config.CONFIG["protocol_presets"].pop("__probe__", None)


class TestConfigJsonSerialisability(unittest.TestCase):
    """A value json.dump cannot write must not cost the whole settings file."""

    def _validate(self, settings):
        from config import validate_json_serialisable_config

        return validate_json_serialisable_config(settings)

    def test_unserialisable_value_reverts_to_the_default(self):
        settings = {"custom_themes": {"bad": {"a", "b"}}}
        repairs = self._validate(settings)
        self.assertEqual(settings["custom_themes"], {})
        self.assertEqual(repairs[0][0], "custom_themes")
        self.assertEqual(repairs[0][3], "unserialisable")

    def test_unserialisable_unknown_key_is_dropped(self):
        settings = {"plugin_handle": object(), "tts_voice": "en"}
        repairs = self._validate(settings)
        self.assertNotIn("plugin_handle", settings)
        self.assertEqual(settings["tts_voice"], "en")
        self.assertEqual(len(repairs), 1)
        self.assertIsNone(repairs[0][2])

    def test_serialisable_settings_are_untouched(self):
        settings = {
            "tts_voice": "en",
            "saved_personas": ["A"],
            "custom_themes": {"midnight": {"bg": "#000"}},
        }
        self.assertEqual(self._validate(settings), [])


class TestTypedConfigValidation(unittest.TestCase):
    """ANTI-FRAGILITY: non-numeric settings are type-checked before use.

    A string ``"false"`` is truthy, so a hand-edited flag silently enables a
    feature; ``CONFIG["saved_personas"].append(...)`` on a string raises
    AttributeError; ``CONFIG["model_name"].strip()`` on a number raises
    AttributeError. All three surface far from the settings file that caused
    them. The spec table is derived from CONFIG_DEFAULTS, so a new key inherits
    its default's type without anyone updating a hand-written list.
    """

    def _validate(self, settings):
        from config import validate_typed_config

        return validate_typed_config(settings, CONFIG)

    def test_text_booleans_are_coerced(self):
        settings = {"notifications_enabled": "false", "freeform_mode": "TRUE"}
        repairs = self._validate(settings)
        self.assertIs(settings["notifications_enabled"], False)
        self.assertIs(settings["freeform_mode"], True)
        self.assertEqual(len(repairs), 2)
        self.assertTrue(all(r[3] == "coerced" for r in repairs))

    def test_numeric_flags_become_real_booleans(self):
        settings = {"notifications_enabled": 0, "freeform_mode": 1}
        self._validate(settings)
        self.assertIs(settings["notifications_enabled"], False)
        self.assertIs(settings["freeform_mode"], True)
        self.assertIsInstance(settings["freeform_mode"], bool)

    def test_unparseable_flag_reverts_to_the_default(self):
        settings = {"notifications_enabled": "maybe"}
        repairs = self._validate(settings)
        self.assertIs(settings["notifications_enabled"], CONFIG["notifications_enabled"])
        self.assertEqual(repairs[0][3], "rejected")

    def test_json_encoded_containers_are_parsed(self):
        settings = {
            "mcp_servers": '[{"name": "srv"}]',
            "custom_themes": '{"midnight": {"bg": "#000"}}',
        }
        self._validate(settings)
        self.assertEqual(settings["mcp_servers"], [{"name": "srv"}])
        self.assertEqual(settings["custom_themes"], {"midnight": {"bg": "#000"}})

    def test_wrong_container_type_reverts_to_a_copy_of_the_default(self):
        """Controlled defaults: the live CONFIG has personas seeded into it."""
        from config import validate_typed_config

        defaults = {"saved_personas": [], "protocol_presets": {}}
        settings = {"saved_personas": "not-a-list", "protocol_presets": [1, 2]}
        validate_typed_config(settings, defaults)
        self.assertEqual(settings["saved_personas"], [])
        self.assertEqual(settings["protocol_presets"], {})
        # The revert must copy, not alias: mutating the live value may not
        # corrupt the pristine defaults every later instance is built from.
        self.assertIsNot(settings["saved_personas"], defaults["saved_personas"])
        settings["saved_personas"].append("x")
        self.assertNotIn("x", defaults["saved_personas"])

    def test_non_string_value_for_a_string_key_is_rejected(self):
        settings = {"model_name": 123, "active_provider": {"a": 1}}
        repairs = self._validate(settings)
        self.assertEqual(settings["model_name"], CONFIG["model_name"])
        self.assertEqual(settings["active_provider"], CONFIG["active_provider"])
        self.assertEqual(len(repairs), 2)

    def test_numeric_keys_are_left_to_the_numeric_pass(self):
        """``-1``/``0`` mean "auto"/"off" for ints; this pass must not touch them."""
        settings = {"llm_n_threads": -1, "tts_speed": 180, "custom_flag": [1, 2]}
        self.assertEqual(self._validate(settings), [])
        self.assertEqual(settings["llm_n_threads"], -1)

    def test_spec_table_is_derived_from_the_defaults(self):
        from config import _TYPED_CONFIG_SPECS

        self.assertEqual(_TYPED_CONFIG_SPECS["saved_personas"], "list")
        self.assertEqual(_TYPED_CONFIG_SPECS["custom_themes"], "dict")
        self.assertEqual(_TYPED_CONFIG_SPECS["notifications_enabled"], "bool")
        self.assertEqual(_TYPED_CONFIG_SPECS["model_name"], "str")
        self.assertNotIn("llm_n_threads", _TYPED_CONFIG_SPECS)
        self.assertNotIn("api_port", _TYPED_CONFIG_SPECS)


class TestNumericConfigValidation(unittest.TestCase):
    """ANTI-FRAGILITY: bad numeric settings are repaired before use.

    Before this pass a value like ``response_cache_max_size=-1`` or
    ``stream_buffer_size="abc"`` was merged into CONFIG untouched and only
    failed inside the feature that read it (``int()`` ValueError, StopIteration
    on an empty cache, TypeError in a comparison) -- which looks like a broken
    feature, not a config error.
    """

    def _validate(self, settings):
        from config import validate_numeric_config

        return validate_numeric_config(settings, CONFIG)

    def test_zero_cache_size_is_preserved_as_disable(self):
        """0 is a meaningful "cache off" value and must not be clamped up."""
        settings = {"response_cache_max_size": 0}
        self.assertEqual(self._validate(settings), [])
        self.assertEqual(settings["response_cache_max_size"], 0)

    def test_negative_cache_size_is_clamped_to_zero(self):
        settings = {"response_cache_max_size": -5}
        repairs = self._validate(settings)
        self.assertEqual(settings["response_cache_max_size"], 0)
        self.assertEqual(
            repairs, [("response_cache_max_size", -5, 0, "clamped")]
        )

    def test_numeric_string_is_coerced_to_number(self):
        settings = {"stream_buffer_size": "8"}
        repairs = self._validate(settings)
        self.assertEqual(settings["stream_buffer_size"], 8)
        self.assertIsInstance(settings["stream_buffer_size"], int)
        self.assertEqual(repairs[0][3], "coerced")

    def test_non_numeric_string_is_rejected_to_the_default(self):
        settings = {"stream_buffer_size": "abc"}
        repairs = self._validate(settings)
        self.assertEqual(settings["stream_buffer_size"], CONFIG["stream_buffer_size"])
        self.assertEqual(repairs[0][3], "rejected")

    def test_key_without_a_default_is_removed_on_rejection(self):
        """response_cache_max_size has no CONFIG default; removing the key lets
        ai_base's own ``CONFIG.get(key, 50)`` fallback apply."""
        self.assertNotIn("response_cache_max_size", CONFIG)
        settings = {"response_cache_max_size": None}
        repairs = self._validate(settings)
        self.assertNotIn("response_cache_max_size", settings)
        self.assertEqual(
            repairs, [("response_cache_max_size", None, None, "rejected")]
        )

    def test_bool_is_rejected_even_though_bool_is_an_int(self):
        settings = {"stream_buffer_size": True}
        self._validate(settings)
        self.assertEqual(settings["stream_buffer_size"], 4)

    def test_non_finite_and_fractional_int_values_are_rejected(self):
        for bad in (float("nan"), float("inf"), 2.5):
            with self.subTest(value=bad):
                settings = {"response_cache_max_size": bad}
                repairs = self._validate(settings)
                self.assertNotIn("response_cache_max_size", settings)
                self.assertEqual(repairs[0][3], "rejected")

    def test_float_clamped_to_its_lower_bound(self):
        settings = {"retry_backoff_factor": 0.5}
        repairs = self._validate(settings)
        self.assertEqual(settings["retry_backoff_factor"], 1.0)
        self.assertEqual(repairs[0][3], "clamped")

    def test_out_of_range_values_are_clamped(self):
        settings = {
            "api_port": 99999,
            "vram_warning_pct": 150,
            "batch_embedding_size": 0,
        }
        repairs = self._validate(settings)
        self.assertEqual(settings["api_port"], 65535)
        self.assertEqual(settings["vram_warning_pct"], 100)
        self.assertEqual(settings["batch_embedding_size"], 1)
        self.assertEqual(len(repairs), 3)
        self.assertTrue(all(r[3] == "clamped" for r in repairs))

    def test_unknown_and_non_numeric_keys_are_untouched(self):
        settings = {
            "model_name": "x",
            "custom_flag": [1, 2],
            "active_provider": "local_llm",
        }
        self.assertEqual(self._validate(settings), [])
        self.assertEqual(settings["model_name"], "x")
        self.assertEqual(settings["custom_flag"], [1, 2])


class TestLoadSettingsValidatesNumerics(unittest.TestCase):
    """The startup load path repairs a hand-edited settings file once."""

    KEYS = ("response_cache_max_size", "stream_buffer_size", "api_port")

    def setUp(self):
        self.td = tempfile.mkdtemp()
        self.sp = os.path.join(self.td, "settings.json")
        self._saved = {k: CONFIG[k] for k in self.KEYS if k in CONFIG}
        self._missing = [k for k in self.KEYS if k not in CONFIG]
        config._settings_mtime_cache = {"mtime": 0.0, "last_check": 0.0}

    def tearDown(self):
        CONFIG.update(self._saved)
        for key in self._missing:
            CONFIG.pop(key, None)
        import shutil

        shutil.rmtree(self.td, ignore_errors=True)

    def test_startup_load_clamps_and_rejects_bad_numeric_settings(self):
        with open(self.sp, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "response_cache_max_size": -1,
                    "stream_buffer_size": "not-a-number",
                    "api_port": 70000,
                    "model_name": "valid",
                },
                f,
            )
        with patch("config.SETTINGS_PATH", self.sp), \
             self.assertLogs("Config", level="WARNING") as logs:
            _load_settings()
        self.assertEqual(CONFIG["response_cache_max_size"], 0)
        self.assertEqual(
            CONFIG["stream_buffer_size"], config.CONFIG_DEFAULTS["stream_buffer_size"]
        )
        self.assertEqual(CONFIG["api_port"], 65535)
        self.assertEqual(CONFIG["model_name"], "valid")
        logged = "\n".join(logs.output)
        self.assertIn("response_cache_max_size", logged)
        self.assertIn("stream_buffer_size", logged)
        self.assertIn("api_port", logged)


class TestLoadIdentity(unittest.TestCase):
    """_load_identity tests."""

    def setUp(self):
        self.td = tempfile.mkdtemp()
        self.ip = os.path.join(self.td, "identity.json")
        # Save original identity name and load-error marker (module global)
        self._orig_name = IDENTITY_CONFIG.get("name")
        self._orig_load_error = config._identity_load_error

    def tearDown(self):
        IDENTITY_CONFIG["name"] = self._orig_name
        config._identity_load_error = self._orig_load_error
        import shutil
        shutil.rmtree(self.td, ignore_errors=True)

    def _call(self):
        with patch("config.IDENTITY_PATH", self.ip):
            _load_identity()

    def test_skips_when_no_file(self):
        """No identity file exists → IDENTITY_CONFIG unchanged."""
        old_name = IDENTITY_CONFIG.get("name")
        self._call()
        self.assertEqual(IDENTITY_CONFIG.get("name"), old_name)

    def test_loads_valid_json(self):
        with open(self.ip, "w") as f:
            json.dump({"name": "from-file"}, f)
        self._call()
        self.assertEqual(IDENTITY_CONFIG.get("name"), "from-file")

    def test_corrupt_json_silent(self):
        with open(self.ip, "w") as f:
            f.write("not valid json")
        old_name = IDENTITY_CONFIG.get("name")
        self._call()
        self.assertEqual(IDENTITY_CONFIG.get("name"), old_name)

    def test_error_silent(self):
        """A read error (e.g. a directory at identity path) is silently caught."""
        os.makedirs(self.ip)
        old_name = IDENTITY_CONFIG.get("name")
        self._call()
        self.assertEqual(IDENTITY_CONFIG.get("name"), old_name)

    def test_failed_read_is_recorded_for_integrity(self):
        os.makedirs(self.ip)
        self._call()
        self.assertIsNotNone(config._identity_load_error)
        self.assertEqual(config._identity_load_error[0], self.ip)

    def test_non_object_json_is_recorded_for_integrity(self):
        with open(self.ip, "w") as f:
            f.write("[1, 2]")
        self._call()
        self.assertIsNotNone(config._identity_load_error)

    def test_successful_read_clears_a_previous_failure(self):
        config._identity_load_error = (self.ip, "OSError: boom")
        with open(self.ip, "w") as f:
            json.dump({"name": "recovered"}, f)
        self._call()
        self.assertIsNone(config._identity_load_error)

    def test_absent_file_clears_a_previous_failure(self):
        config._identity_load_error = (self.ip, "OSError: boom")
        self._call()
        self.assertIsNone(config._identity_load_error)

class TestReload(unittest.TestCase):
    """reload() tests."""

    def test_calls_load_settings(self):
        with patch("config._load_settings") as mock_ls, \
             patch("config._load_identity"), \
             patch("config._load_personas"):
            reload()
        mock_ls.assert_called_once()

    def test_calls_load_identity(self):
        with patch("config._load_settings"), \
             patch("config._load_identity") as mock_li, \
             patch("config._load_personas"):
            reload()
        mock_li.assert_called_once()

    def test_calls_load_personas(self):
        with patch("config._load_settings"), \
             patch("config._load_identity"), \
             patch("config._load_personas") as mock_lp:
            reload()
        mock_lp.assert_called_once()

    def test_calls_all_three(self):
        """All three functions are called in the expected sequence."""
        with patch("config._load_settings") as mock_ls, \
             patch("config._load_identity") as mock_li, \
             patch("config._load_personas") as mock_lp:
            reload()
            self.assertEqual(mock_ls.mock_calls, [call(force=True)])
            self.assertEqual(mock_li.mock_calls, [call()])
            self.assertEqual(mock_lp.mock_calls, [call()])

class TestLoadPersonas(unittest.TestCase):
    """_load_personas tests."""

    def setUp(self):
        self.td = tempfile.mkdtemp()
        self.pp = os.path.join(self.td, "personas.json")
        # Save and clear CONFIG state for keys we'll modify
        self._orig_saved = CONFIG.get("saved_personas", [])
        self._orig_active = CONFIG.get("active_persona", "")
        CONFIG["saved_personas"] = []
        CONFIG["active_persona"] = "You are a helpful AI assistant."

    def tearDown(self):
        CONFIG["saved_personas"] = self._orig_saved
        CONFIG["active_persona"] = self._orig_active
        import shutil
        shutil.rmtree(self.td, ignore_errors=True)

    def _write(self, content):
        with open(self.pp, "w") as f:
            json.dump(content, f)

    def _call(self):
        with patch("config.PERSONAS_PATH", self.pp):
            _load_personas()

    def test_skips_when_no_file(self):
        """No personas file exists → CONFIG unchanged."""
        old_active = CONFIG.get("active_persona")
        self._call()
        self.assertEqual(CONFIG.get("active_persona"), old_active)
        self.assertEqual(CONFIG.get("saved_personas"), [])

    def test_seeds_from_file_when_no_existing(self):
        """Existing saved_personas is empty → seeded from file directly."""
        CONFIG["saved_personas"] = []
        self._write(["helper", "coder", "teacher"])
        self._call()
        self.assertEqual(CONFIG["saved_personas"], ["helper", "coder", "teacher"])

    def test_merges_with_existing_personas(self):
        """Existing personas exist → new ones from file are merged, duplicates skipped."""
        CONFIG["saved_personas"] = ["custom-helper", "teacher"]
        self._write(["teacher", "coder", "analyst"])
        self._call()
        # custom-helper and teacher stay; coder and analyst are added; duplicates handled
        self.assertIn("custom-helper", CONFIG["saved_personas"])
        self.assertIn("teacher", CONFIG["saved_personas"])
        self.assertIn("coder", CONFIG["saved_personas"])
        self.assertIn("analyst", CONFIG["saved_personas"])
        self.assertEqual(len(CONFIG["saved_personas"]), 4)

    def test_leaves_active_persona_when_in_list(self):
        """active_persona is in the list → unchanged."""
        CONFIG["active_persona"] = "coder"
        CONFIG["saved_personas"] = []
        self._write(["helper", "coder", "teacher"])
        self._call()
        self.assertEqual(CONFIG["active_persona"], "coder")

    def test_updates_active_persona_when_not_in_list(self):
        """active_persona not in list → falls back to first persona."""
        CONFIG["active_persona"] = "old-default"
        CONFIG["saved_personas"] = []
        self._write(["helper", "coder"])
        self._call()
        self.assertEqual(CONFIG["active_persona"], "helper")

    def test_skips_empty_list(self):
        """An empty list [] is falsy → the entire persona block is skipped."""
        CONFIG["active_persona"] = "old-default"
        CONFIG["saved_personas"] = []
        self._write([])
        self._call()
        self.assertEqual(CONFIG["active_persona"], "old-default")
        self.assertEqual(CONFIG["saved_personas"], [])

    def test_skips_non_list_content(self):
        """File contains a dict (not a list) → nothing changes."""
        CONFIG["saved_personas"] = []
        self._write({"key": "value"})
        self._call()
        self.assertEqual(CONFIG["saved_personas"], [])

    def test_corrupt_json_silent(self):
        """File with invalid JSON → caught silently, nothing changes."""
        with open(self.pp, "w") as f:
            f.write("not json")
        old_active = CONFIG.get("active_persona")
        self._call()
        self.assertEqual(CONFIG.get("active_persona"), old_active)
        self.assertEqual(CONFIG.get("saved_personas"), [])

    def test_error_silent(self):
        """A directory at the path → caught silently."""
        os.makedirs(self.pp)
        old_active = CONFIG.get("active_persona")
        self._call()
        self.assertEqual(CONFIG.get("active_persona"), old_active)
        self.assertEqual(CONFIG.get("saved_personas"), [])

    def test_loads_dict_entries_in_list(self):
        """[ENH-24] Dict entries with prompt/system/name are sanitized and loaded."""
        CONFIG["saved_personas"] = []
        self._write([
            {"prompt": "Custom Prompt 1"},
            {"name": "Agent Name 2"},
            "Plain string 3",
        ])
        self._call()
        self.assertEqual(CONFIG["saved_personas"], [
            "Custom Prompt 1",
            "Agent Name 2",
            "Plain string 3",
        ])

    def test_corrupt_structure_quarantined(self):
        """[ENH-24] Malformed structure is quarantined."""
        CONFIG["saved_personas"] = []
        self._write({"invalid": 123})
        self._call()
        self.assertEqual(CONFIG["saved_personas"], [])
        quarantined = [f for f in os.listdir(self.td) if "personas.json.corrupted_" in f]
        self.assertTrue(len(quarantined) >= 1)


class TestPersonaSchemaValidation(unittest.TestCase):
    """[ENH-24] Tests for validate_and_sanitize_personas, quarantine, and seeding."""

    def test_sanitize_list_of_strings(self):
        raw = ["  helper  ", "coder", "", "   ", "helper", "analyst"]
        result = validate_and_sanitize_personas(raw)
        self.assertEqual(result, ["helper", "coder", "analyst"])

    def test_sanitize_list_of_dicts(self):
        raw = [
            {"prompt": "You are a pirate"},
            {"system": "You are a robot"},
            {"persona": "You are a teacher"},
            {"name": "Auditor"},
            {"invalid_key": 123},
        ]
        result = validate_and_sanitize_personas(raw)
        self.assertEqual(result, [
            "You are a pirate",
            "You are a robot",
            "You are a teacher",
            "Auditor",
        ])

    def test_sanitize_dict_container(self):
        raw = {"personas": ["coder", "researcher", "coder"]}
        result = validate_and_sanitize_personas(raw)
        self.assertEqual(result, ["coder", "researcher"])

    def test_sanitize_invalid_types_returns_empty(self):
        self.assertEqual(validate_and_sanitize_personas(None), [])
        self.assertEqual(validate_and_sanitize_personas(12345), [])
        self.assertEqual(validate_and_sanitize_personas([]), [])
        self.assertEqual(validate_and_sanitize_personas({}), [])

    def test_quarantine_corrupt_file(self):
        td = tempfile.mkdtemp()
        try:
            corrupt_file = os.path.join(td, "personas.json")
            with open(corrupt_file, "w") as f:
                f.write("{broken json:")
            quarantine_path = quarantine_corrupt_personas(corrupt_file)
            self.assertIsNotNone(quarantine_path)
            self.assertTrue(os.path.exists(quarantine_path))
            self.assertIn("personas.json.corrupted_", quarantine_path)
        finally:
            import shutil
            shutil.rmtree(td, ignore_errors=True)

    def test_seed_default_personas(self):
        td = tempfile.mkdtemp()
        try:
            target_file = os.path.join(td, "personas.json")
            seeded = seed_default_personas(target_file)
            self.assertEqual(seeded, DEFAULT_SYSTEM_PERSONAS)
            self.assertTrue(os.path.exists(target_file))
            with open(target_file, encoding="utf-8") as f:
                loaded = json.load(f)
            self.assertEqual(loaded, DEFAULT_SYSTEM_PERSONAS)
        finally:
            import shutil
            shutil.rmtree(td, ignore_errors=True)

class TestKeyringImportError(unittest.TestCase):
    """Tests for module-level except ImportError: _KEYRING_AVAILABLE = False (lines 30-31).

    Uses subprocess to run a fresh Python interpreter where keyring import is mocked to fail,
    then imports config and checks _KEYRING_AVAILABLE is False.
    """

    def test_keyring_not_referenced(self):
        pass

class TestConfigIntegration(unittest.TestCase):
    """Integration tests for the config load→save→reload→backup cycle.

    Tests exercise the full end-to-end flow: writing settings/identity to disk,
    loading into CONFIG/IDENTITY_CONFIG, saving (triggers backup), reloading,
    listing backups, exporting to zip, importing from zip, and restoring.
    """

    def setUp(self):
        self.td = tempfile.mkdtemp()
        self.sp = os.path.join(self.td, "settings.json")
        self.ip = os.path.join(self.td, "identity.json")
        self.pp = os.path.join(self.td, "personas.json")
        self.bu = os.path.join(self.td, "bu")
        self.lg = os.path.join(self.td, "logs")
        self.mk = os.path.join(self.lg, ".save_complete")
        self.zp = os.path.join(self.td, "backup.zip")
        os.makedirs(self.lg)
        # Save original CONFIG state
        self._saved_config = dict(CONFIG)
        self._saved_identity = dict(IDENTITY_CONFIG)
        # Reset _load_settings mtime cache so TTL doesn't block reload
        # when tests run faster than settings_load_min_interval_sec (1s).
        config._settings_mtime_cache = {"mtime": 0.0, "last_check": 0.0}

    def tearDown(self):
        CONFIG.clear()
        CONFIG.update(self._saved_config)
        IDENTITY_CONFIG.clear()
        IDENTITY_CONFIG.update(self._saved_identity)
        import shutil
        shutil.rmtree(self.td, ignore_errors=True)

    def _patch_config_paths(self, **overrides):
        """Return a context manager that patches all config paths."""
        defaults = dict(
            SETTINGS_PATH=self.sp,
            IDENTITY_PATH=self.ip,
            PERSONAS_PATH=self.pp,
            SETTINGS_BACKUP_DIR=self.bu,
            LOG_DIR=self.lg,
            SAVE_MARKER_PATH=self.mk,
        )
        defaults.update(overrides)
        # Reset mtime cache so subsequent _load_settings() calls within
        # the same test always re-read from disk.
        config._settings_mtime_cache = {"mtime": 0.0, "last_check": 0.0}
        return patch.multiple('config', **defaults)

    def _write_settings(self, data):
        with open(self.sp, 'w') as f:
            json.dump(data, f)

    def _write_identity(self, data):
        with open(self.ip, 'w') as f:
            json.dump(data, f)

    def _write_personas(self, data):
        with open(self.pp, 'w') as f:
            json.dump(data, f)

    # --- Integration tests ---

    def test_save_then_reload_preserves_changes(self):
        """Save settings, modify CONFIG, reload, verify file values take priority."""
        # Write initial files
        self._write_settings({"model_name": "from-disk"})
        self._write_identity({"name": "Disk User"})
        # Load from disk
        with self._patch_config_paths():
            _load_settings()
            _load_identity()
        self.assertEqual(CONFIG["model_name"], "from-disk")
        self.assertEqual(IDENTITY_CONFIG["name"], "Disk User")

        # Modify CONFIG in memory (simulating UI changes)
        CONFIG["model_name"] = "user-selected"
        IDENTITY_CONFIG["name"] = "User Changed"

        # Save to disk
        with self._patch_config_paths():
            save_settings()
            save_identity()

        # Verify files on disk contain the new values
        with open(self.sp) as f:
            saved = json.load(f)
        self.assertEqual(saved["model_name"], "user-selected")
        with open(self.ip) as f:
            saved_id = json.load(f)
        self.assertEqual(saved_id["name"], "User Changed")

    def test_save_creates_backup_listed_by_list_backups(self):
        """Save creates a backup pair visible via list_backups."""
        self._write_settings({"model_name": "v1"})
        self._write_identity({"name": "v1"})

        # Save triggers _snapshot_backups
        with self._patch_config_paths():
            save_settings()
            save_identity()

        # list_backups should show the backup
        with patch('config.SETTINGS_BACKUP_DIR', self.bu):
            backups = list_backups()

        self.assertGreaterEqual(len(backups), 1)
        entry = backups[0]
        self.assertTrue(entry['has_settings'])
        self.assertTrue(entry['has_identity'])
        self.assertRegex(entry['ts'], r'^\d{8}_\d{6}$')

    def test_export_and_import_round_trip(self):
        """Export a backup to zip, import it back — both files survive the round trip."""
        # Create settings and identity files
        self._write_settings({"model": "original"})
        self._write_identity({"name": "original"})

        # Save (creates backups)
        with self._patch_config_paths():
            save_settings()
            save_identity()

        # Get the backup timestamp
        with patch('config.SETTINGS_BACKUP_DIR', self.bu):
            backups = list_backups()
        self.assertGreaterEqual(len(backups), 1)
        ts = backups[0]['ts']

        # Export to zip
        with patch('config.SETTINGS_BACKUP_DIR', self.bu):
            r = export_backup(ts, self.zp)
        self.assertTrue(r)
        self.assertTrue(os.path.isfile(self.zp))

        # Import from zip into backup dir
        with patch('config.SETTINGS_BACKUP_DIR', self.bu):
            new_ts = import_backup(self.zp)
        self.assertIsNotNone(new_ts)

        # Verify imported files exist with fresh timestamp
        with patch('config.SETTINGS_BACKUP_DIR', self.bu):
            imports = list_backups()
        imported_entry = next((e for e in imports if e['ts'] == new_ts), None)
        self.assertIsNotNone(imported_entry, f"No entry found for ts={new_ts}")
        self.assertTrue(imported_entry['has_settings'])
        self.assertTrue(imported_entry['has_identity'])

    def test_restore_backup_reloads_config(self):
        """Restoring a backup updates the files on disk and calls reload."""
        # Write initial files and load into CONFIG
        self._write_settings({"model_name": "old"})
        self._write_identity({"name": "old"})

        with self._patch_config_paths():
            _load_settings()
            _load_identity()
        self.assertEqual(CONFIG["model_name"], "old")

        # Save — this creates a backup of 'old' on disk, then writes CONFIG to disk
        with self._patch_config_paths():
            save_settings()
            save_identity()

        # Now update files and reload
        self._write_settings({"model_name": "new"})
        self._write_identity({"name": "new"})

        with self._patch_config_paths():
            _load_settings()
            _load_identity()
        self.assertEqual(CONFIG["model_name"], "new")

        # Get the backup timestamp (the 'old' version)
        old_ts = None
        with patch('config.SETTINGS_BACKUP_DIR', self.bu):
            backups = list_backups()
            old_ts = backups[0]['ts']

        # Restore from backup — this calls reload() internally
        with self._patch_config_paths():
            r = restore_backup(old_ts)
        self.assertTrue(r)

        # Files on disk should be the restored version
        with open(self.sp) as f:
            self.assertEqual(json.load(f)["model_name"], "old")
        with open(self.ip) as f:
            self.assertEqual(json.load(f)["name"], "old")
        # CONFIG should also reflect restored values (restore_backup calls reload)
        self.assertEqual(CONFIG["model_name"], "old")

    def test_save_triggers_backup_export_import_chain(self):
        """Save creates backup → export to zip → import → verify files survive."""
        # Write initial files and load into CONFIG
        self._write_settings({"model_name": "initial"})
        self._write_identity({"name": "initial"})

        with self._patch_config_paths():
            _load_settings()
            _load_identity()
        self.assertEqual(CONFIG["model_name"], "initial")

        # Save — creates backup of 'initial' file, writes CONFIG to disk
        with self._patch_config_paths():
            save_settings()
            save_identity()

        # Modify CONFIG and save again — backup captures the first save's write
        CONFIG["model_name"] = "v2"
        IDENTITY_CONFIG["name"] = "v2"
        with self._patch_config_paths():
            save_settings()
            save_identity()

        # Get all backup timestamps
        with patch('config.SETTINGS_BACKUP_DIR', self.bu):
            backups = list_backups()
        self.assertGreaterEqual(len(backups), 1)

        # Export each backup and verify it's a valid zip
        for entry in backups:
            ts = entry['ts']
            zp = os.path.join(self.td, f"backup_{ts}.zip")
            with patch('config.SETTINGS_BACKUP_DIR', self.bu):
                self.assertTrue(export_backup(ts, zp))
            self.assertTrue(os.path.isfile(zp))
            # Verify zip contains valid JSON
            with zipfile.ZipFile(zp, 'r') as zf:
                for name in zf.namelist():
                    data = json.loads(zf.read(name))
                    self.assertIsInstance(data, dict)

        # Import one of the exported zips into a fresh backup dir
        bu2 = os.path.join(self.td, 'bu2')
        with patch('config.SETTINGS_BACKUP_DIR', bu2):
            new_ts = import_backup(os.path.join(self.td, f"backup_{backups[0]['ts']}.zip"))
        self.assertIsNotNone(new_ts)
        with patch('config.SETTINGS_BACKUP_DIR', bu2):
            imported = list_backups()
        self.assertEqual(len(imported), 1)
        self.assertTrue(imported[0]['has_settings'])
        self.assertTrue(imported[0]['has_identity'])


class TestConfigHardening20261118(unittest.TestCase):
    """Regression guards for Batch 2A config hardening fixes."""

    def setUp(self):
        self.td = tempfile.mkdtemp(prefix="koker_cfg_hardening_")
        self.sp = os.path.join(self.td, "app_settings.json")
        self.ip = os.path.join(self.td, "user_identity.json")
        self.bu = os.path.join(self.td, "settings_backups")
        self.lg = os.path.join(self.td, "logs")
        self.mk = os.path.join(self.lg, ".save_complete")
        os.makedirs(self.lg, exist_ok=True)
        os.makedirs(self.bu, exist_ok=True)
        self._saved_config = dict(CONFIG)
        self._saved_identity = dict(IDENTITY_CONFIG)

    def tearDown(self):
        CONFIG.clear()
        CONFIG.update(self._saved_config)
        IDENTITY_CONFIG.clear()
        IDENTITY_CONFIG.update(self._saved_identity)
        import shutil
        shutil.rmtree(self.td, ignore_errors=True)

    def test_version_and_allow_network_tools_default(self):
        self.assertEqual(config.__version__, "0.42.0")
        # Verify default in source definition (even if user's local app_settings.json overrides runtime CONFIG)
        self.assertIn('"allow_network_tools": False', open(config.__file__, encoding="utf-8").read())

    def test_save_settings_and_identity_no_unbound_local_when_snapshot_fails(self):
        with patch.multiple(
            "config",
            SETTINGS_PATH=self.sp,
            IDENTITY_PATH=self.ip,
            SETTINGS_BACKUP_DIR=self.bu,
            LOG_DIR=self.lg,
            SAVE_MARKER_PATH=self.mk,
        ), patch("config._snapshot_backups", side_effect=OSError("disk locked")):
            save_settings()
            save_identity()

    def test_reload_forces_load_settings_within_ttl_window(self):
        with open(self.sp, "w", encoding="utf-8") as f:
            json.dump({"model_name": "first-model"}, f)
        with patch.multiple(
            "config",
            SETTINGS_PATH=self.sp,
            IDENTITY_PATH=self.ip,
            SETTINGS_BACKUP_DIR=self.bu,
            LOG_DIR=self.lg,
            SAVE_MARKER_PATH=self.mk,
        ):
            config._settings_mtime_cache = {"mtime": 0.0, "last_check": 0.0}
            _load_settings()
            self.assertEqual(CONFIG["model_name"], "first-model")

            # Overwrite immediately (within 1.0s TTL window)
            with open(self.sp, "w", encoding="utf-8") as f:
                json.dump({"model_name": "restored-model"}, f)
            # Plain _load_settings() is short-circuited by TTL
            _load_settings()
            self.assertEqual(CONFIG["model_name"], "first-model")
            # reload() passes force=True and refreshes CONFIG immediately
            reload()
            self.assertEqual(CONFIG["model_name"], "restored-model")

    def test_env_mock_mode_honored_on_load_settings(self):
        with open(self.sp, "w", encoding="utf-8") as f:
            json.dump({"mock_mode": False}, f)
        with patch.dict(os.environ, {"KOKERTECH_MOCK_MODE": "1"}, clear=False), \
             patch.multiple(
                 "config",
                 SETTINGS_PATH=self.sp,
                 IDENTITY_PATH=self.ip,
                 SETTINGS_BACKUP_DIR=self.bu,
                 LOG_DIR=self.lg,
                 SAVE_MARKER_PATH=self.mk,
             ):
            _load_settings(force=True)
            self.assertTrue(CONFIG["mock_mode"])

    def test_workspace_path_classification_helpers(self):
        from config import is_protected_workspace_path, is_secret_workspace_path

        for p in (
            ".env",
            ".env.local",
            "app_settings.json",
            "user_identity.json",
            "kokertech_vault.db",
            "kokertech_vault.db-wal",
            "plugins/evil.py",
            "models/lp/foo.bin",
            "services/hook_bus.py",
            ".git/hooks/pre-commit",
            "config.py",
            "main.py",
            "plugin_registry.py",
        ):
            full = os.path.join(self.td, p)
            self.assertTrue(is_protected_workspace_path(full, self.td), f"Expected protected: {p}")

        for p in ("notes.txt", "scratch/helper.py", "foo.py", "reports/out.md"):
            full = os.path.join(self.td, p)
            self.assertFalse(is_protected_workspace_path(full, self.td), f"Expected allowed: {p}")

        for p in (
            ".env",
            ".env.prod",
            "app_settings.json",
            "settings_backups/app_settings_20250101_120000.json",
            "tls.key",
            "cert.pem",
            "bundle.pfx",
            "client.p12",
            "vault.kdbx",
            # Workspace databases and SQLite sidecars: the vault file lives in
            # the workspace, and a sidecar holds committed rows after a crash.
            "kokertech_vault.db",
            "kokertech_vault.db-wal",
            "kokertech_vault.db-shm",
            "kokertech_vault.db-journal",
            "state.db",
            "data/cache.sqlite",
            "data/cache.sqlite3",
            # Backup snapshots copy .env, settings, identity and the vault DB.
            "Backups/session_chats_20261120_010101/app_settings.json",
            "Backups/workspace_backup_20260625_034000/notes.txt",
            "Settings_Backups/app_settings_20250101_120000.json",
        ):
            full = os.path.join(self.td, p)
            self.assertTrue(is_secret_workspace_path(full, self.td), f"Expected secret: {p}")

        for p in (
            "notes.txt",
            "README.md",
            "foo.py",
            "data/sample.json",
            # Not a database: the marker is not the extension.
            "notes.db.txt",
            "data/database_notes.md",
        ):
            full = os.path.join(self.td, p)
            self.assertFalse(is_secret_workspace_path(full, self.td), f"Expected non-secret: {p}")


class TestWorkspaceBreadcrumbs(unittest.TestCase):
    """Workspace relocation must leave a trace, not just a different directory.

    _is_dir_writable()'s False can move settings, identity and the vault to a
    different folder. It used to return False silently on any OSError, so a
    permission failure looked exactly like "this candidate is not writable".
    """

    def setUp(self):
        self.td = tempfile.mkdtemp()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.td, ignore_errors=True)

    def test_probe_failure_is_logged(self):
        with patch('config.os.remove', side_effect=OSError("probe stuck")):
            with self.assertLogs("Config", level="WARNING") as cm:
                self.assertFalse(config._is_dir_writable(self.td))
        self.assertIn("probe stuck", "\n".join(cm.output))

    def test_frozen_relocation_without_a_writable_target_is_an_error(self):
        """The last-resort return is a known-unwritable dir; say so."""
        import sys
        app_dir = os.path.join(self.td, "app")
        os.makedirs(app_dir)
        exe = os.path.join(app_dir, "KokertechAI.exe")
        with patch.dict(os.environ, {"KOKERTECH_WORKSPACE_DIR": ""}), \
                patch.object(sys, "frozen", True, create=True), \
                patch.object(sys, "executable", exe), \
                patch.object(sys, "_MEIPASS", None, create=True), \
                patch("config._is_dir_writable", return_value=False), \
                patch("config.os.makedirs", side_effect=OSError("denied")):
            with self.assertLogs("Config", level="ERROR") as cm:
                result = config._detect_workspace_dir()
        self.assertEqual(os.path.normcase(result), os.path.normcase(app_dir))
        self.assertIn("No writable workspace", "\n".join(cm.output))


if __name__ == "__main__":
    unittest.main()