"""
utils/tls_guard.py — Early Windows TLS slot reservation for native DLLs.

On Windows x64, the Thread Environment Block (TEB) provides 64 inline TLS
slots (``TEB.TlsSlots[0..63]``). PyArrow's bundled ``arrow.dll`` (mimalloc)
allocates two TLS slots via ``TlsAlloc()`` and indexes ``TEB + 0x1480 + slot * 8``
directly without falling back to ``TlsExpansionSlots`` when ``slot >= 64``.
Importing ``pyarrow`` after heavy frameworks (PyQt6, QtWebEngine, torch,
llama_cpp) consume >= 64 TLS slots causes ``arrow.dll`` to overwrite
``TEB->FlsData`` with a read-only ``.rdata`` pointer, crashing with
``0xc0000005`` when any thread exits.

Calling ``reserve_pyarrow_tls_slots()`` at application startup before
importing PyQt6/torch/llama_cpp ensures ``pyarrow`` acquires inline slots
well below 64.
"""

from __future__ import annotations

import importlib
import sys


def reserve_pyarrow_tls_slots() -> bool:
    """Pre-load ``pyarrow`` on Windows before heavy frameworks exhaust 64 TLS slots.

    Returns ``True`` when ``pyarrow`` is loaded (or already present in
    ``sys.modules``) on Windows, and ``False`` on non-Windows platforms or
    when ``pyarrow`` is unavailable.
    """
    if sys.platform != "win32":
        return False
    if "pyarrow" in sys.modules:
        return True
    try:
        importlib.import_module("pyarrow")
    except (ImportError, OSError):
        return False
    return True
