"""tests/test_tls_guard.py — Regression guards for Windows TLS slot reservation.

Guards against Windows 0xc0000005 access violations triggered when ``pyarrow``
(``arrow.dll`` / mimalloc) is imported after heavy native libraries exhaust the
64 inline ``TEB.TlsSlots`` entries.
"""

import ast
import os
import subprocess
import sys
from unittest.mock import patch

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _first_pyqt6_import_line(tree: ast.AST) -> int | None:
    """Return the line number of the first top-level PyQt6 import, if any."""
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("PyQt6"):
            return node.lineno
        if isinstance(node, ast.Import):
            if any(alias.name.startswith("PyQt6") for alias in node.names):
                return node.lineno
    return None


def _first_reserve_call_line(tree: ast.AST) -> int | None:
    """Return the line number of the first reserve_pyarrow_tls_slots() call."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id == "reserve_pyarrow_tls_slots":
                return node.lineno
            if isinstance(func, ast.Attribute) and func.attr == "reserve_pyarrow_tls_slots":
                return node.lineno
    return None


class TestTlsGuardUnit:
    """Unit tests for utils.tls_guard.reserve_pyarrow_tls_slots()."""

    def test_returns_false_on_non_windows(self):
        from utils.tls_guard import reserve_pyarrow_tls_slots

        with patch("utils.tls_guard.sys.platform", "linux"), \
             patch("utils.tls_guard.importlib.import_module") as mock_imp:
            assert reserve_pyarrow_tls_slots() is False
        mock_imp.assert_not_called()

    def test_returns_true_when_pyarrow_already_loaded(self):
        from utils.tls_guard import reserve_pyarrow_tls_slots

        with patch("utils.tls_guard.sys.platform", "win32"), \
             patch.dict(sys.modules, {"pyarrow": object()}), \
             patch("utils.tls_guard.importlib.import_module") as mock_imp:
            assert reserve_pyarrow_tls_slots() is True
        mock_imp.assert_not_called()

    def test_returns_false_when_pyarrow_missing(self):
        from utils.tls_guard import reserve_pyarrow_tls_slots

        modules_without_pyarrow = {
            k: v for k, v in sys.modules.items() if k != "pyarrow" and not k.startswith("pyarrow.")
        }
        with patch("utils.tls_guard.sys.platform", "win32"), \
             patch.dict(sys.modules, modules_without_pyarrow, clear=True), \
             patch("utils.tls_guard.importlib.import_module", side_effect=ImportError("missing")):
            assert reserve_pyarrow_tls_slots() is False

    def test_imports_pyarrow_on_windows_when_absent(self):
        from utils.tls_guard import reserve_pyarrow_tls_slots

        modules_without_pyarrow = {
            k: v for k, v in sys.modules.items() if k != "pyarrow" and not k.startswith("pyarrow.")
        }
        with patch("utils.tls_guard.sys.platform", "win32"), \
             patch.dict(sys.modules, modules_without_pyarrow, clear=True), \
             patch("utils.tls_guard.importlib.import_module", return_value=object()) as mock_imp:
            assert reserve_pyarrow_tls_slots() is True
        mock_imp.assert_called_once_with("pyarrow")


class TestTlsGuardEntrypointOrdering:
    """Entrypoint ordering and subprocess crash guards."""

    @pytest.mark.parametrize("rel_path", ["main.py", "app_core.py"])
    # pragma: anti-fragility-orphan-ok
    def test_entrypoints_reserve_pyarrow_before_pyqt6_regression(self, rel_path: str):
        """REGRESSION GUARD for early Windows TLS slot reservation in
        ``main.py`` and ``app_core.py`` before ``PyQt6`` imports.

        ``arrow.dll`` (mimalloc) indexes ``TEB + 0x1480 + slot * 8`` directly
        without fallback to ``TlsExpansionSlots`` when ``TlsAlloc() >= 64``.
        Both entrypoints must call ``reserve_pyarrow_tls_slots()`` strictly
        before importing ``PyQt6`` so ``arrow.dll`` claims inline TEB slots (<64).

        The assertion fires if a refactor removes the guard call or moves
        ``PyQt6`` imports above ``reserve_pyarrow_tls_slots()``.
        """
        path = os.path.join(REPO_ROOT, rel_path)
        with open(path, "r", encoding="utf-8") as f:
            tree = ast.parse(f.read(), filename=path)

        reserve_line = _first_reserve_call_line(tree)
        pyqt_line = _first_pyqt6_import_line(tree)

        assert reserve_line is not None, (
            f"{rel_path} must call reserve_pyarrow_tls_slots() before importing PyQt6"
        )
        assert pyqt_line is not None, f"Expected PyQt6 import in {rel_path}"
        assert reserve_line < pyqt_line, (
            f"{rel_path} calls reserve_pyarrow_tls_slots() on line {reserve_line}, "
            f"after PyQt6 import on line {pyqt_line} (must precede PyQt6)"
        )

    def test_conftest_reserves_pyarrow_tls_slots_at_import(self):
        """REGRESSION GUARD: root conftest.py reserves TLS slots before test collection."""
        path = os.path.join(REPO_ROOT, "conftest.py")
        with open(path, "r", encoding="utf-8") as f:
            tree = ast.parse(f.read(), filename=path)

        reserve_line = _first_reserve_call_line(tree)
        assert reserve_line is not None, (
            "conftest.py must call reserve_pyarrow_tls_slots() at module import time"
        )
        pyqt_line = _first_pyqt6_import_line(tree)
        if pyqt_line is not None:
            assert reserve_line < pyqt_line

    @pytest.mark.native_stack
    @pytest.mark.skipif(sys.platform != "win32", reason="Windows TEB TLS slot layout only")
    # pragma: anti-fragility-orphan-ok
    def test_pyarrow_thread_exit_after_pyqt6_survives_regression(self):
        """REGRESSION GUARD for thread-exit ``0xc0000005`` survival in
        ``utils.tls_guard.reserve_pyarrow_tls_slots`` (``utils/tls_guard.py``).

        Spawns a fresh Python process that calls ``reserve_pyarrow_tls_slots()``
        first, loads PyQt6 (+ optional QtWebEngineWidgets / torch / llama_cpp
        to push subsequent TLS indices past 64), imports ``pandas`` & ``sklearn``
        on a worker thread, joins the thread, and verifies exit code 0.

        The assertion fires with ``0xc0000005`` (``3221225477``) if early
        reservation fails to bind ``arrow.dll`` below inline TEB slot 64.
        """
        script = (
            "import threading\n"
            "from utils.tls_guard import reserve_pyarrow_tls_slots\n"
            "assert reserve_pyarrow_tls_slots() is True\n"
            "import PyQt6.QtWidgets\n"
            "for mod in ('PyQt6.QtWebEngineWidgets', 'llama_cpp', 'torch'):\n"
            "    try:\n"
            "        __import__(mod)\n"
            "    except ImportError:\n"
            "        pass\n"
            "def worker():\n"
            "    import sklearn, pyarrow\n"
            "    try:\n"
            "        import pandas\n"
            "    except ImportError:\n"
            "        pass\n"
            "t = threading.Thread(target=worker)\n"
            "t.start()\n"
            "t.join()\n"
        )
        proc = subprocess.run(  # noqa: S603
            [sys.executable, "-c", script],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert proc.returncode == 0, (
            f"Subprocess crashed with rc={proc.returncode} ({hex(proc.returncode & 0xFFFFFFFF)}): "
            f"stdout={proc.stdout!r}, stderr={proc.stderr!r}"
        )
