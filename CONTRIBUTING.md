# Contributing to KokertechAI

Thank you for your interest in contributing to KokertechAI! We welcome improvements, bug fixes, and plugins that align with our offline-first, local-only architecture.

---

## Development Setup

1. **Clone the repository**:
   ```bash
   git clone https://github.com/StallionNz/KokertechAI.git
   cd KokertechAI
   ```

2. **Create and activate a virtual environment**:
   ```bash
   python -m venv .venv
   source .venv/Scripts/activate  # Windows Git Bash
   # or: .venv\Scripts\Activate.ps1
   ```

3. **Install locked dependencies**:
   ```bash
   pip install --require-hashes --no-deps -r requirements.lock
   ```

---

## Core Engineering Invariants

All contributions must adhere to the project's zero-trust engineering rules:

1. **PyQt6 GUI Thread Affinity**:
   - Background threads, hotkeys, and workers must **never** mutate Qt widgets or UI elements directly.
   - Always marshal UI updates from non-Qt background threads (`threading.Thread`) via `utils.qt_dispatch.run_on_main_thread(...)`, `QMetaObject.invokeMethod(..., Qt.ConnectionType.QueuedConnection)`, or a `pyqtSignal`. Never call `QTimer.singleShot(0, ...)` from a plain `threading.Thread` (it lacks a Qt event loop so callbacks are silently dropped).

2. **SQLite Concurrency & Lock Defense**:
   - Every SQLite connection must configure `timeout=15.0`.
   - Always close connections in deterministic `try ... finally: conn.close()` blocks.

3. **Typed Exception Handling**:
   - No bare `except:` or blind `except Exception:`. Catch specific exception tuples (e.g., `(OSError, ValueError, RuntimeError)`).

4. **Offline-First & Zero Telemetry**:
   - Do not introduce cloud dependencies, telemetry, or external tracking calls into the core application.

---

## Pre-Flight Verification

Before submitting a Pull Request, verify that all pre-flight quality gates pass locally:

```bash
# Run the full pre-flight quality gate suite (or --fast for quick subset)
python scripts/run_all_gates.py

# Run the full test suite via the chunked parallel runner (monolithic pytest is unsupported)
python scripts/run_parallel_chunked.py
```

---

## Releasing

Cutting a release is a tag push, not a manual workflow run. The full runbook
— version bump checklist, the Python 3.11 reproduction, tag ordering and the
draft-release step — lives in [`docs/RELEASING.md`](docs/RELEASING.md).

---

## Submitting Pull Requests

1. Create a feature branch: `git checkout -b feature/my-feature`
2. Ensure all gates pass and zero new Ruff lint violations are introduced (`python scripts/assert_no_new_lint.py`)
3. Write targeted unit tests in `tests/` covering new logic or bug fixes.
4. Commit with clear, descriptive messages and open a PR against `master`.
