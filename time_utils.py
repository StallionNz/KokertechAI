"""Timezone policy and timestamp helpers.

Policy (2026-11-25):

* **Instant arithmetic** uses :func:`utc_now` / :func:`utc_stamp_from_epoch` and keeps
  ``timezone.utc`` attached.
* **Storage and display** in this codebase use naive local wall-clock strings
  (``"%Y-%m-%d %H:%M:%S"``) in SQLite columns, session JSON files and log lines.
  Existing rows, retention cutoffs (``datetime('now','localtime')``) and
  ``strptime`` parsers all assume that shape, so switching the stored format is a
  schema migration, not a lint fix. :func:`local_stamp` / :func:`local_stamp_str`
  produce the same bytes as the ``datetime.now()`` calls they replace, but derive
  them from an explicit UTC instant so no call site is ambiguous any more.
* ``vault/search.py``, ``vault/journal.py`` and ``vault/graph.py`` already parse
  stored stamps as UTC while the writers emit local wall clock. Unifying both on
  UTC (plus back-filling existing rows) is the tracked follow-up described under
  ``DTZ005`` in ``LINT_DEBT_REPORT_KokertechAI_20261125.md``.

No function here reads the wall clock without an explicit timezone.
"""

import time
from datetime import datetime, timezone

DEFAULT_FORMAT = "%Y-%m-%d %H:%M:%S"


def utc_now() -> datetime:
    """Return the current instant as a timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


def utc_stamp_from_epoch(ts: float) -> datetime:
    """Return a timezone-aware UTC datetime for a POSIX timestamp."""
    return datetime.fromtimestamp(ts, tz=timezone.utc)


def local_now() -> datetime:
    """Return the current instant as a timezone-aware local datetime."""
    return utc_now().astimezone()


def local_stamp() -> datetime:
    """Return the current local wall clock as a naive datetime (storage format)."""
    return local_now().replace(tzinfo=None)


def local_stamp_from_epoch(ts: float) -> datetime:
    """Return the local wall clock for a POSIX timestamp (storage format)."""
    return utc_stamp_from_epoch(ts).astimezone().replace(tzinfo=None)


def local_stamp_str(fmt: str = DEFAULT_FORMAT) -> str:
    """Format the current local wall clock; identical to ``datetime.now().strftime``."""
    return local_stamp().strftime(fmt)


def parse_local_stamp(value: str, fmt: str = DEFAULT_FORMAT) -> datetime:
    """Parse a stored local wall-clock string into a timezone-aware local datetime."""
    parts = time.strptime(value, fmt)[:6]
    return datetime(*parts, tzinfo=local_now().tzinfo)
