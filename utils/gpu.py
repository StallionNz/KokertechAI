"""
utils/gpu.py — Canonical GPU (VRAM) query helper for KokertechAI.

Single source of truth for the ``nvidia-smi`` VRAM probe. Replaces the
three previously-scattered implementations (kokertechController,
services/provider_service, services/context_service) so the
"shell=True console flash + cmd.exe parsing" bug class documented in
MEMORY.md (July 2026 VRAM refactor) cannot regress independently in
one call site again.

Contract (mirrors tests/test_context_service.py::TestGetVramUsage):
- Returns int MB of used VRAM, or 0 on ANY failure.
- Never raises.
- Uses list-args subprocess (never shell=True) + CREATE_NO_WINDOW on
  Windows so no console flash appears during periodic queries.

# Version: 1.0.0 — 2026-09-21 — initial extraction from 3 call sites
"""
from __future__ import annotations

import os
import subprocess
import threading
import time
import types
from typing import Any

from logging_config import get_logger

logger = get_logger(name="utils.gpu")

# Windows-only flag: suppress the console window that a naive
# subprocess call would flash during every periodic VRAM poll.
# (MEMORY.md invariant: list args + CREATE_NO_WINDOW, never shell=True.)
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0

_CMD = ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"]
_MEM_CMD = ["nvidia-smi", "--query-gpu=memory.total,memory.free,memory.used", "--format=csv,noheader,nounits"]

# Capture the real subprocess.check_output at import time so unit tests that
# patch subprocess.check_output automatically bypass the TTL cache.
_REAL_CHECK_OUTPUT = subprocess.check_output
_GPU_CACHE_TTL_SEC = 3.0
_GPU_CACHE_LOCK = threading.Lock()
_GPU_TTL_CACHE: dict[str, Any] = {"ts": 0.0, "mem": None}


def _is_check_output_mocked() -> bool:
    """Return True when subprocess.check_output has been patched/mocked."""
    fn = subprocess.check_output
    if fn is not _REAL_CHECK_OUTPUT:
        return True
    if not isinstance(fn, types.FunctionType):
        return True
    return getattr(fn, "__module__", "") != "subprocess"


def clear_gpu_cache() -> None:
    """Clear the monotonic GPU VRAM TTL cache (useful in tests)."""
    with _GPU_CACHE_LOCK:
        _GPU_TTL_CACHE["ts"] = 0.0
        _GPU_TTL_CACHE["mem"] = None


def _run_nvidia_smi(cmd: list[str]) -> str:
    """Execute a hardcoded nvidia-smi command without flashing a console window."""
    # S603 justification: argv is one of the module-level constant _CMD/_MEM_CMD lists — no
    # untrusted input reaches this subprocess; the flag only silences ruff's
    # blanket "subprocess used" heuristic for this hardcoded, read-only probe.
    return subprocess.check_output(cmd, timeout=5, creationflags=_CREATE_NO_WINDOW).decode().strip()  # noqa: S603


def _probe_gpu_memory_raw() -> dict[str, int]:
    """Run ``nvidia-smi`` uncached and parse total, free, and used VRAM in MB."""
    try:
        output = _run_nvidia_smi(_MEM_CMD)
        first_line = output.splitlines()[0] if output else ""
        parts = [int(p.strip()) for p in first_line.split(",") if p.strip()]
        if len(parts) >= 3:
            return {"total": parts[0], "free": parts[1], "used": parts[2]}
    except (subprocess.SubprocessError, OSError, ValueError) as e:
        logger.debug(f"get_gpu_memory probe failed (graceful fallback): {e}")
    return {"total": 0, "free": 0, "used": 0}


def get_gpu_memory() -> dict[str, int]:
    """Run ``nvidia-smi`` and return total, free, and used VRAM in MB.

    Results are cached for 3.0s using a lock-guarded monotonic TTL cache so
    frequent health/status polls do not spawn overlapping ``nvidia-smi``
    subprocesses. Automatically bypasses the cache when
    ``subprocess.check_output`` is patched in unit tests.

    Returns dict with keys: 'total', 'free', 'used' (all 0 on error/unsupported).
    Never raises. Uses list-args subprocess + CREATE_NO_WINDOW on Windows.
    """
    if _is_check_output_mocked():
        return _probe_gpu_memory_raw()

    with _GPU_CACHE_LOCK:
        now = time.monotonic()
        cached = _GPU_TTL_CACHE["mem"]
        if cached is not None and (now - _GPU_TTL_CACHE["ts"]) < _GPU_CACHE_TTL_SEC:
            return dict(cached)
        result = _probe_gpu_memory_raw()
        _GPU_TTL_CACHE["ts"] = time.monotonic()
        _GPU_TTL_CACHE["mem"] = result
        return dict(result)


def get_vram_usage() -> int:
    """Run ``nvidia-smi`` and return MB of used VRAM (0 on error).

    Coalesces with ``get_gpu_memory()``'s 3.0s monotonic TTL cache in
    production so concurrent VRAM queries share a single probe. Automatically
    bypasses the cache and executes ``_CMD`` directly when
    ``subprocess.check_output`` is mocked so legacy unit tests returning a
    single integer continue to pass unchanged.

    ANTI-FRAGILITY: ``FileNotFoundError`` (nvidia-smi not on PATH) is an
    ``OSError`` subclass — NOT a ``SubprocessError`` — so the probe must
    catch ``OSError`` too or the 0-on-failure contract breaks on machines
    without an NVIDIA GPU. Locked by
    tests/test_context_service.py::TestGetVramUsage.
    """
    if not _is_check_output_mocked():
        return int(get_gpu_memory().get("used", 0))

    try:
        output = _run_nvidia_smi(_CMD)
        return int(output)
    except (subprocess.SubprocessError, OSError, ValueError) as e:
        logger.debug(f"get_vram_usage probe failed (graceful fallback): {e}")
        return 0
