"""
resource_history.py - Persistent ring buffer for resource usage history.
"""

import json
import os
import time
import threading



from logging_config import get_logger

logger = get_logger(name="MemoryVault")

class ResourceHistoryRingBuffer:
    """Persistent ring buffer for resource usage history (VRAM, RAM, disk)."""

    def __init__(self, max_entries: int, save_path: str, debounce_seconds: float = 30.0):
        self.max_entries = max_entries
        self.save_path = save_path
        self.debounce_seconds = debounce_seconds
        self._lock = threading.Lock()
        self._data: list = []
        self._dirty: bool = False
        self._last_save_ts: float = 0.0

    @classmethod
    def load(cls, save_path: str, max_entries: int = 300) -> "ResourceHistoryRingBuffer":
        """Load persisted history from a JSON file, or create an empty buffer."""
        instance = cls(max_entries=max_entries, save_path=save_path)
        if os.path.isfile(save_path):
            try:
                with open(save_path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
            except (json.JSONDecodeError, OSError, UnicodeDecodeError, ValueError):
                loaded = []
            # Zero-trust: only a list of dict snapshots is a valid history.
            if not isinstance(loaded, list):
                loaded = []
            instance._data = [e for e in loaded if isinstance(e, dict)][-max_entries:]
        return instance

    def push(self, cpu: float, ram: float, vram: float, disk: float) -> None:
        """Append a metric snapshot with auto-trim and debounced save."""
        entry = {
            "ts": time.time(),
            "cpu": cpu,
            "ram": ram,
            "vram": vram,
            "disk": disk,
        }
        with self._lock:
            self._data.append(entry)
            if len(self._data) > self.max_entries:
                self._data = self._data[-self.max_entries:]
            self._dirty = True

    def get_series(self, metric: str) -> list[float]:
        """Return the time series for a named metric (e.g. 'cpu', 'ram')."""
        with self._lock:
            return [entry[metric] for entry in self._data if metric in entry]

    def save_immediate(self) -> None:
        """Force an immediate persist (no debounce)."""
        self._write()
        with self._lock:
            self._dirty = False
            self._last_save_ts = time.time()

    def save(self, force: bool = False) -> None:
        """Persist data to the JSON save path (debounced every debounce_seconds if dirty)."""
        now = time.time()
        with self._lock:
            if not force and self._last_save_ts > 0.0:
                if not self._dirty or (now - self._last_save_ts) < self.debounce_seconds:
                    return
        self._write()
        with self._lock:
            self._dirty = False
            self._last_save_ts = now

    def _write(self) -> None:
        """Write data to disk atomically (tmp file + os.replace; no debounce)."""
        try:
            parent = os.path.dirname(self.save_path)
            if parent:
                os.makedirs(parent, exist_ok=True)
        except OSError as exc:
            logger.debug(f"ResourceHistory mkdir failed: {exc}")
        with self._lock:
            snapshot = list(self._data)
        tmp_path = f"{self.save_path}.tmp"
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(snapshot, f)
            os.replace(tmp_path, self.save_path)
        except (OSError, TypeError, ValueError) as exc:
            logger.debug(f"ResourceHistory save failed: {exc}")
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except OSError as cleanup_exc:
                logger.debug(f"ResourceHistory tmp cleanup failed: {cleanup_exc}")

    def __len__(self) -> int:
        with self._lock:
            return len(self._data)

    def __getitem__(self, index):
        with self._lock:
            return self._data[index]

    def latest(self, n: int = 10) -> list:
        """Return the most recent *n* entries."""
        with self._lock:
            return self._data[-n:] if self._data else []

    def clear(self) -> None:
        """Clear all data."""
        with self._lock:
            self._data.clear()
