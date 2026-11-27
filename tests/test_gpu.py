"""tests/test_gpu.py — Unit and regression tests for utils/gpu.py VRAM TTL cache.

REGRESSION GUARD (2026-11-18 Audit Fix 9):
- Verifies lock-guarded 3.0s monotonic TTL cache coalesces ``get_vram_usage()``
  and ``get_gpu_memory()`` into a single ``nvidia-smi`` probe.
- Verifies automatic cache bypass when ``subprocess.check_output`` is patched
  so legacy unit tests remain 100% isolated and deterministic.
"""

from __future__ import annotations

import subprocess
import threading
import unittest
from unittest.mock import patch

from utils import gpu


class TestGpuVramTtlCache(unittest.TestCase):
    """Test TTL caching, coalescing, expiry, concurrency, and mock bypass in utils.gpu."""

    def setUp(self):
        gpu.clear_gpu_cache()

    def tearDown(self):
        gpu.clear_gpu_cache()

    def test_ttl_cache_coalesces_gpu_memory_and_vram_usage(self):
        """REGRESSION GUARD: get_gpu_memory() and get_vram_usage() share one cached probe within 3.0s."""
        fake_now = [100.0]
        with patch("utils.gpu.time.monotonic", side_effect=lambda: fake_now[0]), \
             patch("utils.gpu._run_nvidia_smi", return_value="12288, 8192, 4096") as mock_smi:
            mem1 = gpu.get_gpu_memory()
            mem2 = gpu.get_gpu_memory()
            used = gpu.get_vram_usage()

        self.assertEqual(mem1, {"total": 12288, "free": 8192, "used": 4096})
        self.assertEqual(mem2, {"total": 12288, "free": 8192, "used": 4096})
        self.assertEqual(used, 4096)
        mock_smi.assert_called_once_with(gpu._MEM_CMD)

    def test_ttl_cache_expires_after_3_seconds(self):
        """Cache refreshes once monotonic clock advances >= 3.0 seconds."""
        fake_now = [100.0]
        responses = iter(["12288, 8192, 4096", "12288, 6144, 6144"])
        with patch("utils.gpu.time.monotonic", side_effect=lambda: fake_now[0]), \
             patch("utils.gpu._run_nvidia_smi", side_effect=lambda _cmd: next(responses)) as mock_smi:
            first = gpu.get_vram_usage()
            fake_now[0] = 102.5
            still_cached = gpu.get_vram_usage()
            fake_now[0] = 103.1
            refreshed = gpu.get_vram_usage()

        self.assertEqual(first, 4096)
        self.assertEqual(still_cached, 4096)
        self.assertEqual(refreshed, 6144)
        self.assertEqual(mock_smi.call_count, 2)

    def test_cached_dict_is_defensively_copied(self):
        """Mutating a returned dict must not corrupt the cached entry."""
        with patch("utils.gpu._run_nvidia_smi", return_value="8192, 4096, 2048"):
            first = gpu.get_gpu_memory()
            first["used"] = 999999
            second = gpu.get_gpu_memory()

        self.assertEqual(second["used"], 2048)

    def test_concurrent_callers_share_single_probe(self):
        """Lock-guarded cache prevents thundering herd across concurrent threads."""
        results = []
        errors = []
        barrier = threading.Barrier(6)

        def _worker():
            try:
                barrier.wait(timeout=2.0)
                results.append(gpu.get_vram_usage())
            except (RuntimeError, ValueError, threading.BrokenBarrierError) as exc:
                errors.append(exc)

        with patch("utils.gpu._run_nvidia_smi", return_value="16384, 12000, 4384") as mock_smi:
            threads = [threading.Thread(target=_worker) for _ in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5.0)

        self.assertEqual(errors, [])
        self.assertEqual(results, [4384] * 6)
        mock_smi.assert_called_once()

    def test_subprocess_mock_automatically_bypasses_cache(self):
        """ANTI-FRAGILITY: patching subprocess.check_output bypasses TTL cache for unit test isolation."""
        with patch("subprocess.check_output", return_value=b"1111\n"):
            self.assertEqual(gpu.get_vram_usage(), 1111)
        with patch("subprocess.check_output", return_value=b"2222\n"):
            self.assertEqual(gpu.get_vram_usage(), 2222)
        with patch("subprocess.check_output", return_value=b"8000, 6000, 2000\n"):
            self.assertEqual(gpu.get_gpu_memory(), {"total": 8000, "free": 6000, "used": 2000})
        with patch("subprocess.check_output", side_effect=FileNotFoundError("nvidia-smi")):
            self.assertEqual(gpu.get_vram_usage(), 0)
            self.assertEqual(gpu.get_gpu_memory(), {"total": 0, "free": 0, "used": 0})

    def test_probe_error_returns_zeros_without_raising(self):
        """Probe errors degrade gracefully to 0 without raising."""
        with patch("utils.gpu._run_nvidia_smi", side_effect=subprocess.TimeoutExpired(cmd="nvidia-smi", timeout=5)):
            self.assertEqual(gpu.get_gpu_memory(), {"total": 0, "free": 0, "used": 0})
            self.assertEqual(gpu.get_vram_usage(), 0)


if __name__ == "__main__":
    unittest.main()
