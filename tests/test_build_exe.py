"""tests/test_build_exe.py — Dedicated unit tests for PyInstaller packaging helper."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, mock_open, patch

from scripts import build_exe


class TestBuildExeCommandConstruction(unittest.TestCase):
    """Test command construction and flag configuration in scripts/build_exe.py."""

    def test_build_exe_aborts_when_pyinstaller_missing(self):
        """ANTI-FRAGILITY: build_exe exits 1 cleanly when PyInstaller is unavailable."""
        with patch.dict(sys.modules, {"PyInstaller": None}), \
             patch("sys.argv", ["build_exe.py"]):
            ret = build_exe.main()
        self.assertEqual(ret, 1)

    def test_build_exe_detects_running_process_and_aborts(self):
        """ANTI-FRAGILITY: build_exe aborts with error 1 if kokertechai.exe is currently active."""
        mock_proc = MagicMock()
        mock_proc.info = {"name": "kokertechai.exe", "pid": 12345}

        with patch.dict(sys.modules, {"PyInstaller": MagicMock()}), \
             patch("sys.argv", ["build_exe.py"]), \
             patch("importlib.util.find_spec", return_value=object()), \
             patch("psutil.process_iter", return_value=[mock_proc]):
            ret = build_exe.main()

        self.assertEqual(ret, 1)

    def test_build_exe_constructs_onedir_command_with_all_data_and_hidden_imports(self):
        """ANTI-FRAGILITY: build_exe passes required bundle data paths and hidden imports."""
        captured_cmd = []
        stage_root = tempfile.mkdtemp(prefix="kt_stage_")

        def fake_call(cmd, **kwargs):
            captured_cmd.extend(cmd)
            return 0

        try:
            with patch.dict(sys.modules, {"PyInstaller": MagicMock()}), \
                 patch("sys.argv", ["build_exe.py", "--onedir", "--skip-smoke-test"]), \
                 patch("importlib.util.find_spec", return_value=object()), \
                 patch("psutil.process_iter", return_value=[]), \
                 patch("subprocess.call", side_effect=fake_call), \
                 patch("scripts.build_exe._stage_bundle_folder", side_effect=lambda ws, sr, fld: os.path.join(stage_root, fld)), \
                 patch("os.makedirs"), \
                 patch("shutil.copy2"), \
                 patch("builtins.open", mock_open()):
                ret = build_exe.main()
        finally:
            shutil.rmtree(stage_root, ignore_errors=True)

        self.assertEqual(ret, 0)
        self.assertIn("--name=KokertechAI", captured_cmd)
        self.assertIn("--onedir", captured_cmd)
        self.assertIn("--windowed", captured_cmd)

        # Verify key data bundle entries use os.pathsep
        add_data_entries = [arg for arg in captured_cmd if arg.startswith("--add-data=")]
        for folder in ("assets", "plugins", "vault", "services", "tabs", "cli", "static"):
            self.assertTrue(
                any(f"{os.pathsep}{folder}" in entry for entry in add_data_entries),
                f"Expected {folder} in PyInstaller --add-data bundle with os.pathsep",
            )

        # Verify hidden imports including utils.tls_guard and dynamic plugin deps
        hidden_imports = [arg.replace("--hidden-import=", "") for arg in captured_cmd if arg.startswith("--hidden-import=")]
        for mod in (
            "PyQt6", "config", "memory_vault", "vault", "services", "tabs",
            "cli", "cli.commands", "cli.session", "utils.tls_guard",
            "bs4", "docx", "openpyxl", "pandas", "pypdf", "send2trash",
            "joblib", "duckduckgo_search", "flask", "fastapi", "uvicorn", "starlette", "networkx",
        ):
            self.assertIn(mod, hidden_imports)

        # Verify QtWebEngine uses valid module namespaces and pyarrow is collected
        self.assertNotIn("--collect-all=PyQt6_WebEngine", captured_cmd)
        self.assertIn("--collect-submodules=PyQt6.QtWebEngineCore", captured_cmd)
        self.assertIn("--collect-submodules=PyQt6.QtWebEngineWidgets", captured_cmd)
        self.assertIn("--collect-data=PyQt6.QtWebEngineCore", captured_cmd)
        self.assertIn("--collect-all=pyarrow", captured_cmd)

    def test_build_exe_supports_onefile_flag_and_dist_dir(self):
        """ANTI-FRAGILITY: build_exe --onefile sets --onefile and targets dist/ directly."""
        captured_cmd = []
        tmp_ws = tempfile.mkdtemp(prefix="kt_onefile_")

        def fake_call(cmd, **kwargs):
            captured_cmd.extend(cmd)
            return 0

        try:
            with patch.dict(sys.modules, {"PyInstaller": MagicMock()}), \
                 patch("scripts.build_exe.WORKSPACE_DIR", tmp_ws), \
                 patch("sys.argv", ["build_exe.py", "--onefile", "--skip-smoke-test"]), \
                 patch("importlib.util.find_spec", return_value=object()), \
                 patch("psutil.process_iter", return_value=[]), \
                 patch("subprocess.call", side_effect=fake_call):
                ret = build_exe.main()

            self.assertEqual(ret, 0)
            self.assertIn("--onefile", captured_cmd)
            self.assertNotIn("--onedir", captured_cmd)
            self.assertTrue(os.path.isdir(os.path.join(tmp_ws, "dist", "models")))
            self.assertTrue(os.path.isfile(os.path.join(tmp_ws, "dist", "models", "README.txt")))
        finally:
            shutil.rmtree(tmp_ws, ignore_errors=True)

    def test_smoke_test_bundle_detects_stray_pyc_and_runs_offscreen(self):
        """ANTI-FRAGILITY: smoke_test_bundle rejects stray .pyc and runs exe with QT_QPA_PLATFORM=offscreen."""
        tmp_dist = tempfile.mkdtemp(prefix="kt_smoke_bundle_")
        try:
            for sub in ("assets", "plugins", "templates", "static"):
                os.makedirs(os.path.join(tmp_dist, "_internal", sub))
            os.makedirs(os.path.join(tmp_dist, "models"))
            with open(os.path.join(tmp_dist, "models", "README.txt"), "w", encoding="utf-8") as f:
                f.write("ok")
            with open(os.path.join(tmp_dist, "LICENSE"), "w", encoding="utf-8") as f:
                f.write("AGPL")
            with open(os.path.join(tmp_dist, "KokertechAI.exe"), "wb") as f:
                f.write(b"MZ")

            # Clean bundle passes when subprocess exits 0 with --smoke-check.
            # communicate() must drain the pipes; wait() alone deadlocks once
            # llama.cpp's model-load log fills the OS pipe buffer.
            mock_proc = MagicMock()
            mock_proc.returncode = 0
            mock_proc.communicate.return_value = ("KOKERTECH_SMOKE_OK\n", "")
            mock_proc.poll.return_value = 0
            with patch("subprocess.Popen", return_value=mock_proc) as mock_popen:
                rc = build_exe.smoke_test_bundle(tmp_dist, onefile=False, timeout_s=1.0)
            self.assertEqual(rc, 0)
            mock_proc.wait.assert_not_called()
            self.assertEqual(mock_popen.call_args.args[0], [os.path.join(tmp_dist, "KokertechAI.exe"), "--smoke-check"])
            self.assertEqual(mock_popen.call_args.kwargs["env"]["QT_QPA_PLATFORM"], "offscreen")

            # TimeoutExpired must FAIL (return 1), never false-positive pass
            import subprocess
            timeout_proc = MagicMock()
            timeout_proc.communicate.side_effect = [
                subprocess.TimeoutExpired(cmd="exe", timeout=1.0),
                ("", ""),
            ]
            timeout_proc.poll.return_value = 0
            with patch("subprocess.Popen", return_value=timeout_proc):
                rc_timeout = build_exe.smoke_test_bundle(tmp_dist, onefile=False, timeout_s=1.0)
            self.assertEqual(rc_timeout, 1)
            timeout_proc.kill.assert_called_once()

            # Stray .pyc causes smoke test failure
            with open(os.path.join(tmp_dist, "_internal", "plugins", "bad.pyc"), "wb") as f:
                f.write(b"pyc")
            self.assertEqual(build_exe.smoke_test_bundle(tmp_dist, onefile=False), 1)
        finally:
            shutil.rmtree(tmp_dist, ignore_errors=True)

    def test_prune_bundle_bloat_and_hidden_imports_clean(self):
        """ANTI-FRAGILITY: post-build prune strips *.lib/*.h/*.hpp/cmake and drops undeclared hidden imports."""
        for removed_mod in ("ddgs", "cryptography", "keyring"):
            self.assertNotIn(removed_mod, build_exe.PLUGIN_HIDDEN_IMPORTS)

        tmp_dist = tempfile.mkdtemp(prefix="kt_prune_bundle_")
        try:
            llama_lib = os.path.join(tmp_dist, "_internal", "llama_cpp", "lib")
            cmake_dir = os.path.join(llama_lib, "cmake")
            os.makedirs(cmake_dir)
            for fname in ("llama.dll", "llama.lib", "llama.h", "ggml.hpp"):
                with open(os.path.join(llama_lib, fname), "wb") as f:
                    f.write(b"x")
            with open(os.path.join(cmake_dir, "llamaConfig.cmake"), "w", encoding="utf-8") as f:
                f.write("# cmake")

            pruned = build_exe._prune_bundle_bloat(tmp_dist)
            self.assertEqual(pruned, 4)
            self.assertTrue(os.path.isfile(os.path.join(llama_lib, "llama.dll")))
            self.assertFalse(os.path.exists(os.path.join(llama_lib, "llama.lib")))
            self.assertFalse(os.path.exists(os.path.join(llama_lib, "llama.h")))
            self.assertFalse(os.path.exists(os.path.join(llama_lib, "ggml.hpp")))
            self.assertFalse(os.path.exists(cmake_dir))
        finally:
            shutil.rmtree(tmp_dist, ignore_errors=True)

        # Fallback version when no changelog exists matches 0.43.0
        tmp_empty = tempfile.mkdtemp(prefix="kt_ver_empty_")
        try:
            self.assertEqual(build_exe.get_project_version(tmp_empty), ((0, 43, 0, 0), "0.43.0"))
        finally:
            shutil.rmtree(tmp_empty, ignore_errors=True)

    def test_stage_bundle_folder_excludes_pycache_and_dev_artifacts(self):
        """ANTI-FRAGILITY: staged data excludes __pycache__, *.pyc, repo_graph_*, and dashboard_preview.png."""
        tmp_ws = tempfile.mkdtemp(prefix="kt_stage_ws_")
        try:
            assets_dir = os.path.join(tmp_ws, "assets")
            pycache_dir = os.path.join(assets_dir, "__pycache__")
            os.makedirs(pycache_dir)
            with open(os.path.join(pycache_dir, "x.cpython-314.pyc"), "wb") as f:
                f.write(b"pyc")
            with open(os.path.join(assets_dir, "repo_graph_data.json"), "w", encoding="utf-8") as f:
                f.write("{}")
            with open(os.path.join(assets_dir, "dashboard_preview.png"), "wb") as f:
                f.write(b"png")
            with open(os.path.join(assets_dir, "keep.txt"), "w", encoding="utf-8") as f:
                f.write("keep")

            stage_root = os.path.join(tmp_ws, "build", "staged_data")
            staged = build_exe._stage_bundle_folder(tmp_ws, stage_root, "assets")
            self.assertTrue(os.path.isfile(os.path.join(staged, "keep.txt")))
            self.assertFalse(os.path.exists(os.path.join(staged, "__pycache__")))
            self.assertFalse(os.path.exists(os.path.join(staged, "repo_graph_data.json")))
            self.assertFalse(os.path.exists(os.path.join(staged, "dashboard_preview.png")))
        finally:
            shutil.rmtree(tmp_ws, ignore_errors=True)

    def test_stage_bundle_folder_is_idempotent_across_rebuilds(self):
        """ANTI-FRAGILITY: re-staging into an existing stage root must not raise WinError 183."""
        tmp_ws = tempfile.mkdtemp(prefix="kt_stage_twice_")
        try:
            os.makedirs(os.path.join(tmp_ws, "plugins", "nested"))
            with open(os.path.join(tmp_ws, "plugins", "nested", "keep.txt"), "w", encoding="utf-8") as f:
                f.write("keep")

            stage_root = os.path.join(tmp_ws, "build", "staged_data")
            first = build_exe._stage_bundle_folder(tmp_ws, stage_root, "plugins")
            second = build_exe._stage_bundle_folder(tmp_ws, stage_root, "plugins")
            self.assertEqual(first, second)
            self.assertTrue(os.path.isfile(os.path.join(second, "nested", "keep.txt")))
        finally:
            shutil.rmtree(tmp_ws, ignore_errors=True)

    def test_smoke_test_fails_when_exe_missing(self):
        """ANTI-FRAGILITY: --smoke-test exits 1 when KokertechAI.exe does not exist."""
        tmp_ws = tempfile.mkdtemp(prefix="kt_smoke_missing_")
        try:
            with patch("scripts.build_exe.WORKSPACE_DIR", tmp_ws), \
                 patch("sys.argv", ["build_exe.py", "--smoke-test"]):
                ret = build_exe.main()
            self.assertEqual(ret, 1)
        finally:
            shutil.rmtree(tmp_ws, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
