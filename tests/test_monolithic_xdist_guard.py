"""Regression tests for the monolithic-xdist refusal and the chunked runner.

A monolithic ``-n auto`` run of the whole tests/ tree crashes an xdist worker
with a native Windows access violation and then stalls at session end, so the
default invocation is deliberately SERIAL. Two pieces keep that from silently
regressing:

1. ``conftest.py::_refuse_monolithic_xdist`` turns a whole-tree parallel
   invocation into an actionable exit 2 before a worker can crash.
2. ``scripts/run_parallel_chunked.py`` requests parallelism explicitly
   (``-n auto`` / ``-n N``) instead of inheriting it from pytest.ini, so
   making the default serial cannot quietly turn the CI-identical run serial.

ANTI-FRAGILITY: if the conftest hook stops being called, or pytest.ini grows
``-n auto`` back, or the runner starts relying on the ini default, these tests
fail here instead of in a 20-minute hung CI run.
"""

import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from _pytest.outcomes import Exit

REPO_ROOT = Path(__file__).resolve().parent.parent
RUNNER_PATH = REPO_ROOT / "scripts" / "run_parallel_chunked.py"
BYPASS_ENV = "KOKERTECH_ALLOW_MONOLITHIC_XDIST"

_spec = importlib.util.spec_from_file_location("run_parallel_chunked", RUNNER_PATH)
runner = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(runner)


class _FakeInvocation:
    def __init__(self, args):
        self.args = tuple(args)


class _FakeConfig:
    """Minimal stand-in for pytest's Config, as seen by the conftest guard."""

    def __init__(self, args, numprocesses):
        self.invocation_params = _FakeInvocation(args)
        self._numprocesses = numprocesses

    def getoption(self, name, default=None):
        assert name == "numprocesses", f"unexpected option lookup: {name}"
        return self._numprocesses


_ROOT_CONFTEST_PATH = REPO_ROOT / "conftest.py"
_ROOT_CONFTEST = None


def _root_conftest():
    """Return the REPO-ROOT conftest module (not ``tests/conftest.py``).

    Inside a pytest session ``sys.modules["conftest"]`` resolves to
    ``tests/conftest.py``, so a plain ``import conftest`` would exercise the
    wrong module. Prefer the already-imported root module when pytest kept it
    under a different key; otherwise load it from its file. Never registered
    as a plugin — this only reaches the pure decision function.
    """
    global _ROOT_CONFTEST
    if _ROOT_CONFTEST is None:
        for candidate in list(sys.modules.values()):
            path = getattr(candidate, "__file__", None)
            if (
                path
                and Path(path).resolve() == _ROOT_CONFTEST_PATH
                and hasattr(candidate, "_refuse_monolithic_xdist")
            ):
                _ROOT_CONFTEST = candidate
                break
        else:
            spec = importlib.util.spec_from_file_location("root_conftest_module", _ROOT_CONFTEST_PATH)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            _ROOT_CONFTEST = module
    return _ROOT_CONFTEST


def _guard(args, numprocesses):
    return _root_conftest()._refuse_monolithic_xdist(_FakeConfig(args, numprocesses))


# ---------------------------------------------------------------------------
# Refusal decision matrix
# ---------------------------------------------------------------------------


def test_refuses_whole_tree_with_auto_workers(monkeypatch):
    monkeypatch.delenv(BYPASS_ENV, raising=False)
    with pytest.raises(Exit) as excinfo:
        _guard(["tests"], "auto")
    assert excinfo.value.returncode == 2
    message = str(excinfo.value)
    assert "Refusing a monolithic" in message
    assert "run_parallel_chunked.py" in message
    assert BYPASS_ENV in message


def test_refuses_bare_invocation_with_explicit_worker_count(monkeypatch):
    monkeypatch.delenv(BYPASS_ENV, raising=False)
    with pytest.raises(Exit) as excinfo:
        _guard([], "8")
    assert excinfo.value.returncode == 2


def test_allows_explicit_test_files(monkeypatch):
    monkeypatch.delenv(BYPASS_ENV, raising=False)
    assert _guard(["tests/test_config.py", "tests/test_workers.py"], "auto") is None


def test_allows_explicit_node_id(monkeypatch):
    monkeypatch.delenv(BYPASS_ENV, raising=False)
    assert _guard(["tests\\test_config.py::TestX::test_y"], "4") is None


def test_allows_serial_runs(monkeypatch):
    monkeypatch.delenv(BYPASS_ENV, raising=False)
    assert _guard(["tests"], 0) is None
    assert _guard(["tests"], "0") is None
    assert _guard(["tests"], None) is None


def test_bypass_env_var_allows_whole_tree(monkeypatch):
    monkeypatch.setenv(BYPASS_ENV, "1")
    assert _guard(["tests"], "auto") is None


def test_guard_is_wired_into_pytest_configure():
    """End-to-end: the real CLI refuses instead of crashing a worker."""
    env = {k: v for k, v in os.environ.items() if k != BYPASS_ENV}
    result = subprocess.run(  # noqa: S603 -- fixed argv, no shell, no untrusted input
        [sys.executable, "-m", "pytest", "-n", "auto",
         "-p", "no:cacheprovider", "--collect-only"],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    combined = (result.stdout or "") + (result.stderr or "")
    assert result.returncode == 2, f"expected exit 2, got {result.returncode}:\n{combined}"
    assert "Refusing a monolithic full-suite xdist run" in combined


# ---------------------------------------------------------------------------
# Default invocation stays serial
# ---------------------------------------------------------------------------


def test_pytest_ini_default_addopts_is_serial():
    text = (REPO_ROOT / "pytest.ini").read_text(encoding="utf-8")
    addopts = re.search(r"^addopts\s*=\s*(.+)$", text, re.MULTILINE)
    assert addopts, "pytest.ini has no addopts line"
    assert re.search(r"(?:^|\s)-n(?:\s|=|$)", addopts.group(1)) is None, (
        "pytest.ini addopts re-enables xdist by default"
    )
    assert "--dist" not in addopts.group(1)
    assert re.search(r"^\s*numprocesses\s*=", text, re.MULTILINE) is None


# ---------------------------------------------------------------------------
# Chunked runner asks for parallelism itself
# ---------------------------------------------------------------------------


class _FakeProc:
    pid = 1

    def wait(self, timeout=None):
        return 0


def _capture_chunk_command(monkeypatch, tmp_path, chunk):
    recorded = {}

    def _fake_popen(cmd, **kwargs):
        recorded["cmd"] = list(cmd)
        return _FakeProc()

    monkeypatch.setattr(runner, "LOG_DIR", str(tmp_path))
    monkeypatch.setattr(runner.subprocess, "Popen", _fake_popen)
    rc, _elapsed, _log = runner.run_chunk(0, chunk)
    assert rc == 0
    return recorded["cmd"]


def test_run_chunk_requests_auto_workers_explicitly(monkeypatch, tmp_path):
    cmd = _capture_chunk_command(monkeypatch, tmp_path, {"files": ["test_alpha.py"], "workers": None})
    assert cmd[cmd.index("-n") + 1] == "auto"
    assert cmd[cmd.index("--dist") + 1] == "loadscope"
    assert os.path.join("tests", "test_alpha.py") in cmd


def test_run_chunk_caps_isolated_worker_count(monkeypatch, tmp_path):
    cmd = _capture_chunk_command(monkeypatch, tmp_path, {"files": ["test_stress_integration.py"], "workers": 0})
    assert cmd[cmd.index("-n") + 1] == "0"
    assert cmd[cmd.index("--dist") + 1] == "loadscope"
