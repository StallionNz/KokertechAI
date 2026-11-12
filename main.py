"""
main.py - Primary entry point for KokertechAI.
Launches the PyQt6 desktop GUI dashboard (app_core.py).
"""
import sys
import os

# Prevent OpenMP runtime conflict between PyTorch (Intel OpenMP) and llama.dll (LLVM OpenMP)
os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")

# Ensure workspace root is in sys.path
WORKSPACE = os.path.dirname(os.path.abspath(__file__))
if WORKSPACE not in sys.path:
    sys.path.insert(0, WORKSPACE)

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication
from PyQt6.QtGui import QIcon, QGuiApplication
from app_core import KokertechDashboard
import traceback
from datetime import datetime, timezone


def _fatal_exception_handler(exc_type, exc_value, exc_traceback):
    """Log fatal uncaught exceptions to crash.log before terminating."""
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc_value, exc_traceback)
        return
    import tempfile
    ts = datetime.now(timezone.utc).isoformat()
    for target_dir in (WORKSPACE, tempfile.gettempdir()):
        try:
            crash_log = os.path.join(target_dir, "crash.log")
            with open(crash_log, "a", encoding="utf-8") as f:
                f.write(f"\n--- FATAL EXCEPTION ({ts}) ---\n")
                traceback.print_exception(exc_type, exc_value, exc_traceback, file=f)
            break
        except OSError:
            # best-effort: fall through to temp directory if workspace is read-only
            continue
    sys.__excepthook__(exc_type, exc_value, exc_traceback)


sys.excepthook = _fatal_exception_handler


def main():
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

    app = QApplication(sys.argv)
    icon_path = os.path.join(WORKSPACE, "kokertech.ico")
    if os.path.exists(icon_path):
        app_icon = QIcon(icon_path)
        app.setWindowIcon(app_icon)

    window = KokertechDashboard()
    if os.path.exists(icon_path):
        window.setWindowIcon(QIcon(icon_path))

    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
