"""tests/test_build_installer_exe.py — Unit and integration tests for KokertechAI_Setup.exe builder."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
import zipfile
from unittest.mock import patch

from scripts import build_installer_exe


class TestBuildInstallerExe(unittest.TestCase):
    """Verify trailer geometry, payload collection, C# stub compilation, and silent extraction."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="kt_test_installer_")

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_trailer_roundtrip_and_bounds_regression(self):
        """Regression test for 32-byte ``KTSETUP1`` EOF trailer framing in
        ``scripts.build_installer_exe.build_trailer_bytes`` and ``parse_trailer_bytes``.

        Guarantees deterministic ``<8sQQQ`` little-endian serialization (32 bytes)
        so the C# ``SubStream`` locates exact Zip64 boundaries without copying
        multi-hundred-MB payloads into ``%TEMP%``.

        The ValueError assertions fire if trailer magic, struct width, or positive
        geometry invariants are weakened.
        """
        raw = build_installer_exe.build_trailer_bytes(
            zip_offset=65536,
            zip_length=734003200,
            entry_count=1842,
        )
        self.assertEqual(len(raw), 32)
        offset, length, count = build_installer_exe.parse_trailer_bytes(raw)
        self.assertEqual((offset, length, count), (65536, 734003200, 1842))

        with self.assertRaises(ValueError):
            build_installer_exe.build_trailer_bytes(zip_offset=-1, zip_length=100, entry_count=1)
        with self.assertRaises(ValueError):
            build_installer_exe.parse_trailer_bytes(b"BADMAGIC" + b"\x00" * 24)

    def test_collect_payload_entries_excludes_bytecode_and_bundles_voices_and_lp(self):
        """ANTI-FRAGILITY: ``collect_payload_entries`` stages frozen app files,
        Piper ONNX voices into ``_internal/voice_models/``, and Vulkan/CPU DLLs
        into ``_internal/models/lp/`` while stripping stray ``.pyc`` files.

        Invariant: ``collect_payload_entries()`` in ``scripts/build_installer_exe.py``.

        ``see tests/test_build_installer_exe.py::test_trailer_roundtrip_and_bounds_regression``
        """
        ws = os.path.join(self.temp_dir, "ws")
        dist_app = os.path.join(ws, "dist", "KokertechAI")
        os.makedirs(os.path.join(dist_app, "_internal", "plugins", "__pycache__"))
        os.makedirs(os.path.join(ws, "voice_models"))
        os.makedirs(os.path.join(ws, "models", "lp"))

        with open(os.path.join(dist_app, "KokertechAI.exe"), "wb") as f:
            f.write(b"MZ_FAKE")
        with open(os.path.join(dist_app, "_internal", "plugins", "tool.py"), "w", encoding="utf-8") as f:
            f.write("x = 1\n")
        with open(os.path.join(dist_app, "_internal", "plugins", "__pycache__", "tool.pyc"), "wb") as f:
            f.write(b"bad_pyc")
        with open(os.path.join(ws, "voice_models", "en_US-lessac-medium.onnx"), "wb") as f:
            f.write(b"onnx_voice")
        with open(os.path.join(ws, "models", "lp", "ggml-vulkan.dll"), "wb") as f:
            f.write(b"dll_bytes")
        with open(os.path.join(ws, "models", "lp", "llama-bench.exe"), "wb") as f:
            f.write(b"skip_cli_exe")

        entries = build_installer_exe.collect_payload_entries(ws, dist_app)
        arcnames = {arc for _, arc in entries}

        self.assertIn("KokertechAI.exe", arcnames)
        self.assertIn("_internal/plugins/tool.py", arcnames)
        self.assertIn("_internal/voice_models/en_US-lessac-medium.onnx", arcnames)
        self.assertIn("_internal/models/lp/ggml-vulkan.dll", arcnames)
        self.assertNotIn("_internal/models/lp/llama-bench.exe", arcnames)
        self.assertFalse(any(a.endswith(".pyc") for a in arcnames))

    @unittest.skipUnless(sys.platform == "win32", "Windows csc.exe test")
    def test_end_to_end_csharp_stub_compile_and_silent_extract(self):
        """ANTI-FRAGILITY: Compiles real C# Setup Wizard stub with ``csc.exe``,
        appends a Zip64 payload + 32-byte ``KTSETUP1`` footer, and runs
        ``--verify-footer`` and ``--silent --dir=<target> --no-shortcuts`` to
        verify real streaming extraction, ``.portable`` marker creation, and
        sidecar ``.gguf`` model copying.

        Invariant: ``compile_installer_stub()`` and ``append_zip64_payload()``
        in ``scripts/build_installer_exe.py``.

        ``see tests/test_build_installer_exe.py::test_trailer_roundtrip_and_bounds_regression``
        """
        csc = build_installer_exe.find_csc_compiler()
        if not csc:
            self.skipTest("csc.exe not available on this Windows host")

        src_file = os.path.join(self.temp_dir, "KokertechAI.exe")
        with open(src_file, "wb") as f:
            f.write(b"MZ_SYNTHETIC_APP_BINARY")
        readme_src = os.path.join(self.temp_dir, "README.txt")
        with open(readme_src, "w", encoding="utf-8") as f:
            f.write("Place GGUF models here.\n")

        stub_exe = os.path.join(self.temp_dir, "stub", "KokertechSetupStub.exe")
        cs_src = build_installer_exe.generate_csharp_installer_source("0.42.0", 1024 * 1024)
        rc = build_installer_exe.compile_installer_stub(csc, cs_src, stub_exe)
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.isfile(stub_exe))

        installer_dir = os.path.join(self.temp_dir, "usb_drive")
        os.makedirs(installer_dir, exist_ok=True)
        # Drop a sidecar .gguf next to the installer to verify automatic sidecar copy
        sidecar_gguf = os.path.join(installer_dir, "mini-test.gguf")
        with open(sidecar_gguf, "wb") as f:
            f.write(b"GGUF_TEST_WEIGHTS")

        setup_exe = os.path.join(installer_dir, "KokertechAI_Setup.exe")
        build_installer_exe.append_zip64_payload(
            stub_exe_path=stub_exe,
            output_exe_path=setup_exe,
            file_entries=[
                (src_file, "KokertechAI.exe"),
                (readme_src, "models/README.txt"),
            ],
            helper_scripts=build_installer_exe.generate_helper_scripts(),
        )

        # Verify Zip64 stream is readable at exact offset
        with open(setup_exe, "rb") as f:
            f.seek(-build_installer_exe.TRAILER_SIZE, os.SEEK_END)
            z_off, z_len, z_cnt = build_installer_exe.parse_trailer_bytes(
                f.read(build_installer_exe.TRAILER_SIZE)
            )
            f.seek(z_off)
            import io
            zbytes = io.BytesIO(f.read(z_len))
            with zipfile.ZipFile(zbytes, "r") as zf:
                self.assertIn("KokertechAI.exe", zf.namelist())
        self.assertEqual(z_cnt, 5)

        # Execute --verify-footer and --silent install
        import subprocess
        v_res = subprocess.run([setup_exe, "--verify-footer"], check=False, timeout=20)  # noqa: S603
        self.assertEqual(v_res.returncode, 0)

        target_install = os.path.join(self.temp_dir, "installed_drive", "KokertechAI")
        s_res = subprocess.run(  # noqa: S603
            [setup_exe, "--silent", f"--dir={target_install}", "--no-shortcuts"],
            check=False,
            timeout=30,
        )
        self.assertEqual(s_res.returncode, 0)
        self.assertTrue(os.path.isfile(os.path.join(target_install, "KokertechAI.exe")))
        self.assertTrue(os.path.isfile(os.path.join(target_install, ".portable")))
        self.assertTrue(os.path.isfile(os.path.join(target_install, "install_manifest.json")))
        self.assertTrue(os.path.isfile(os.path.join(target_install, "Download_Starter_Model.cmd")))
        self.assertTrue(os.path.isfile(os.path.join(target_install, "models", "mini-test.gguf")))

    def test_main_aborts_cleanly_when_csc_missing(self):
        """Verify main() returns exit code 1 when csc.exe is unavailable."""
        fake_dist = os.path.join(self.temp_dir, "dist", "KokertechAI")
        os.makedirs(fake_dist)
        with open(os.path.join(fake_dist, "KokertechAI.exe"), "wb") as f:
            f.write(b"MZ")

        with patch("scripts.build_installer_exe.find_csc_compiler", return_value=None):
            rc = build_installer_exe.main([f"--dist-dir={fake_dist}", "--skip-smoke-test"])
        self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()
