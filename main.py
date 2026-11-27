"""
main.py - Primary entry point for KokertechAI.
Launches the PyQt6 desktop GUI dashboard (app_core.py).
"""
import sys
import os

# Prevent OpenMP runtime conflict between PyTorch (Intel OpenMP) and llama.dll (LLVM OpenMP)
os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")
if "--smoke-check" in sys.argv:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"

# Ensure workspace root is in sys.path
WORKSPACE = os.path.dirname(os.path.abspath(__file__))
if WORKSPACE not in sys.path:
    sys.path.insert(0, WORKSPACE)

# Reserve Windows inline TEB TLS slots (<64) for pyarrow/arrow.dll before heavy
# frameworks (PyQt6, QtWebEngine, torch, llama_cpp) exhaust the 64-slot block.
from utils.tls_guard import reserve_pyarrow_tls_slots

reserve_pyarrow_tls_slots()

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication
from PyQt6.QtGui import QIcon, QGuiApplication
from app_core import (
    KokertechDashboard,
    _crash_log_candidate_dirs,
    _fatal_exception_handler as _shared_fatal_exception_handler,
    _thread_exception_handler as _shared_thread_exception_handler,
    install_exception_hooks,
)


def _fatal_exception_handler(exc_type, exc_value, exc_traceback):
    """Log fatal uncaught exceptions to crash.log before terminating."""
    _shared_fatal_exception_handler(
        exc_type,
        exc_value,
        exc_traceback,
        candidate_dirs=_crash_log_candidate_dirs(__file__),
    )


def _thread_exception_handler(args):
    """Log fatal uncaught background thread exceptions to crash.log."""
    _shared_thread_exception_handler(
        args,
        candidate_dirs=_crash_log_candidate_dirs(__file__),
    )


def main(argv=None):
    cli_args = list(sys.argv[1:] if argv is None else argv)
    smoke_check = "--smoke-check" in cli_args
    if smoke_check:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"

    install_exception_hooks(
        sys_hook=_fatal_exception_handler,
        thread_hook=_thread_exception_handler,
    )
    # Set explicit AppUserModelID on Windows for taskbar icon separation
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("kokertech.ai.dashboard.v2")
    except (AttributeError, OSError):  # noqa: S110
        pass

    try:
        QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
        )
    except (AttributeError, TypeError):
        pass

    qt_argv = [sys.argv[0]] + [arg for arg in cli_args if arg != "--smoke-check"]
    app = (QApplication.instance() or QApplication(qt_argv)) if smoke_check else QApplication(qt_argv)
    from config import _resolve_bundled_dir
    ws_icon = os.path.join(WORKSPACE, "kokertech.ico")
    icon_path = ws_icon if os.path.exists(ws_icon) else _resolve_bundled_dir("kokertech.ico")
    if os.path.exists(icon_path):
        app_icon = QIcon(icon_path)
        app.setWindowIcon(app_icon)

    window = KokertechDashboard()
    if os.path.exists(icon_path):
        window.setWindowIcon(QIcon(icon_path))

    if smoke_check:
        import plugin_registry
        plugins = getattr(plugin_registry.registry, "plugins", {})
        if len(plugins) <= 0:
            sys.stderr.write("KOKERTECH_SMOKE_FAIL: no plugins loaded\n")
            sys.stderr.flush()
            window.close()
            app.processEvents()
            return 1
        window.close()
        app.processEvents()
        sys.stdout.write("KOKERTECH_SMOKE_OK\n")
        sys.stdout.flush()
        return 0

    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
