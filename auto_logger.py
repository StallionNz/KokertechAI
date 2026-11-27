"""
auto_logger.py — Stream interception, journaling, and crash hooks.

Provides:
  - AutoOutputInterceptor: wraps stdout/stderr to tee output to a log file
  - journal_event: thread-safe JSONL journal writer
  - get_session_events / get_session_stats: journal query helpers
  - init_auto_logging: boots interceptors + global excepthook
"""
import enum
import json
import os
import sys
import threading

from logging_config import get_logger
from time_utils import local_stamp, local_stamp_from_epoch, local_stamp_str, utc_now, utc_stamp_from_epoch


logger = get_logger(name="MemoryVault")

# Default journal file path — used by journal_event() and friends.
JOURNAL_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "data",
    "session_journal.jsonl",
)

# Module-level lock for thread-safe journal writes.
_journal_lock = threading.Lock()

# Module-level session-start sentinel (set by init_auto_logging).
_session_start: float = 0.0


class AutoOutputInterceptor:
    """Intercepts writes to an output stream and tees them to a log file.

    Wraps an original stream (e.g. sys.stdout) so that all writes are
    forwarded to the original stream AND appended to a log file with an
    ``[AUTO]`` prefix for easy filtering.
    """

    def __init__(self, original_stream, log_file_path):
        self._original = original_stream
        self._log_path = log_file_path
        self._lock = threading.Lock()
        # Open the log file once up front so write() doesn't reopen per call.
        try:
            self._log_fh = open(log_file_path, "a", encoding="utf-8")
        except (OSError, PermissionError):
            self._log_fh = None

    def write(self, text):
        # Forward to original stream (always, even for None/empty).
        try:
            self._original.write(text)
        except Exception:  # noqa: BLE001, S110 — original stream write must never raise
            # silent-catch audit: intentional — forwarding to the original
            # stream must not raise from inside a logging write.
            pass
        # Write to log file (skip empty/whitespace-only, prefix each line).
        if text is not None and text.strip() and self._log_fh:
            try:
                with self._lock:
                    for line in text.splitlines(keepends=True):
                        if line.strip():
                            self._log_fh.write(f"[AUTO] {line}")
                    self._log_fh.flush()
            except (OSError, AttributeError):
                # silent-catch audit: intentional — log-writer failures must not recurse into logging.
                pass

    def flush(self):
        try:
            self._original.flush()
        except Exception:  # noqa: BLE001, S110 — original stream flush must never raise
            # silent-catch audit: intentional — flushing the original stream
            # must not raise from inside a logging flush.
            pass
        if self._log_fh:
            try:
                with self._lock:
                    self._log_fh.flush()
            except (OSError, AttributeError):
                # silent-catch audit: intentional — log-writer flush failures must not recurse into logging.
                pass


class EventCategory(enum.Enum):
    SESSION = "session"
    TASK = "task"
    PROVIDER = "provider"
    PLUGIN = "plugin"
    ERROR = "error"
    WARNING = "warning"
    AUDIT = "audit"
    SYSTEM = "system"
    PERF = "performance"


def journal_event(category, message, data=None):
    """Thread-safe: write a structured event to the session journal.

    Args:
        category: One of EventCategory values (or custom string).
        message: Human-readable event description.
        data: Optional structured data dict.
    """
    if data is None:
        data = {}
    cat_val = category.value if hasattr(category, "value") else category
    entry = {
        "timestamp": local_stamp_str("%Y-%m-%dT%H:%M:%S"),
        "category": cat_val,
        "message": message,
        "data": data,
        "session_offset_s": max(0, int((utc_now() - utc_stamp_from_epoch(_session_start)).total_seconds()))
        if _session_start > 0
        else 0,
    }
    with _journal_lock:
        try:
            journal_dir = os.path.dirname(JOURNAL_PATH)
            if journal_dir:
                os.makedirs(journal_dir, exist_ok=True)
            with open(JOURNAL_PATH, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
        except (OSError, PermissionError, TypeError, ValueError):
            # graceful fallback: never crash caller when journal path is unwritable
            pass


def get_session_events(category=None, limit=100):
    """Read recent journal events from the tail backwards, optionally filtered by category.

    Args:
        category: Optional category string to filter by.
        limit: Maximum number of events to return (default 100).

    Returns:
        List of event dicts (most recent first, up to ``limit``).
    """
    if limit is not None and limit <= 0:
        return []
    if not os.path.isfile(JOURNAL_PATH):
        return []
    events = []
    chunk_size = 8192
    try:
        with open(JOURNAL_PATH, "rb") as f:
            f.seek(0, os.SEEK_END)
            pos = f.tell()
            if pos == 0:
                return []
            buffer = bytearray()
            while pos > 0 and (limit is None or len(events) < limit):
                read_size = min(chunk_size, pos)
                pos -= read_size
                f.seek(pos)
                buffer = f.read(read_size) + buffer
                split_lines = buffer.split(b"\n")
                if pos > 0:
                    buffer = split_lines[0]
                    complete_lines = split_lines[1:]
                else:
                    complete_lines = split_lines
                    buffer = bytearray()
                for raw_line in reversed(complete_lines):
                    line_str = raw_line.decode("utf-8", errors="replace").strip()
                    if not line_str:
                        continue
                    try:
                        entry = json.loads(line_str)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(entry, dict):
                        continue
                    if category and entry.get("category") != category:
                        continue
                    events.append(entry)
                    if limit is not None and len(events) >= limit:
                        break
    except (OSError, PermissionError):
        return []
    return events[:limit] if limit is not None else events


def get_session_stats():
    """Return session statistics: event counts by category, session duration.

    Returns:
        Dict with keys: session_start, duration_seconds, total_events, by_category.
    """
    total = 0
    by_category = {}
    if os.path.isfile(JOURNAL_PATH):
        try:
            with open(JOURNAL_PATH, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        entry = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(entry, dict):
                        continue
                    total += 1
                    cat = entry.get("category", "unknown")
                    by_category[cat] = by_category.get(cat, 0) + 1
        except (OSError, PermissionError):
            # graceful fallback: return partial stats when journal cannot be read
            pass
    duration = (utc_now() - utc_stamp_from_epoch(_session_start)).total_seconds() if _session_start > 0 else 0.0
    return {
        "session_start": local_stamp_from_epoch(_session_start).isoformat() if _session_start > 0 else "",
        "duration_seconds": int(duration),
        "total_events": total,
        "by_category": by_category,
    }


def init_auto_logging(log_file):
    """Inject stream interceptors and global exception handlers into the runtime.

    Call this at the absolute top of your execution entry scripts.

    Failure modes are tolerated wherever reasonable (invalid paths,
    permission errors, locked files). The interceptor hooks are installed
    even when the underlying log file cannot be prepared, so the rest of the
    app still runs — just without local log persistence.
    """
    global _session_start
    _session_start = utc_now().timestamp()

    # Write a session-break marker to the log file (if possible).
    try:
        log_dir = os.path.dirname(log_file)
        if log_dir:
            os.makedirs(log_dir, exist_ok=True)
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(f"\n{'=' * 60}\n")
            f.write(f"NEW AUTO-LOGGING SESSION — {local_stamp().isoformat()}\n")
            f.write(f"{'=' * 60}\n\n")
    except (OSError, PermissionError):
        # graceful fallback: run without session-break marker if log path is unwritable
        pass

    # Replace stdout / stderr with interceptors.
    try:
        sys.stdout = AutoOutputInterceptor(sys.__stdout__, log_file)
        sys.stderr = AutoOutputInterceptor(sys.__stderr__, log_file)
    except Exception:  # noqa: BLE001, S110 — interceptor install fallback (logging may be broken)
        pass

    # Set a global excepthook that logs unhandled exceptions.
    _original_excepthook = sys.excepthook

    def _auto_excepthook(exc_type, exc_value, exc_tb):
        try:
            stderr_write = getattr(sys.stderr, "write", None)
            if stderr_write:
                import traceback
                stderr_write(
                    f"[AUTO] Unhandled exception: {exc_type.__name__}: {exc_value}\n"
                )
                stderr_write("".join(traceback.format_tb(exc_tb)))
        except Exception:  # noqa: BLE001, S110 — excepthook logging guard must not mask the crash
            # silent-catch audit: intentional — the excepthook must reach the
            # original crash handler even when logging itself fails.
            pass
        # Always call the original excepthook so the default crash handler runs.
        if _original_excepthook:
            _original_excepthook(exc_type, exc_value, exc_tb)

    sys.excepthook = _auto_excepthook

    # Write a session-started journal event.
    try:
        journal_event("session", f"Session started — log_file={log_file}")
    except Exception:  # noqa: BLE001, S110 — journal write is best-effort
        pass
