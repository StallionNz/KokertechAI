"""
tabs/context.py — Shared DashboardContext for composition-based tab decoupling.

Encapsulates shared core dependencies across dashboard tabs and mixins:
- controller: KokertechController instance
- file_logger: Logger instance for durable disk logging
- log_to_audit: Callable UI audit logging function
- audit_signal: PyQt signal for cross-thread audit marshaling
- config: Application configuration dictionary

This eliminates duck-typing and cross-tab private widget access.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional


@dataclass
class DashboardContext:
    """Strongly-typed composition context for KokertechDashboard and its tabs."""
    controller: Any = None
    file_logger: Any = None
    log_to_audit: Optional[Callable[..., Any]] = None
    audit_signal: Any = None
    config: Dict[str, Any] = field(default_factory=dict)
    restore_chat_input: Optional[Callable[[str], None]] = None
    switch_tab: Optional[Callable[[int], None]] = None

    def log(self, message: str, is_debug: bool = False) -> None:
        """Safe audit logging helper that dispatches through log_to_audit, audit_signal, or file_logger."""
        if is_debug and not self.get_config("debug_logging", False):
            return
        import threading
        is_main = threading.current_thread() == threading.main_thread()
        logged = False
        if not is_main and self.audit_signal is not None and hasattr(self.audit_signal, "emit"):
            try:
                self.audit_signal.emit(message)
                logged = True
            except (RuntimeError, TypeError, AttributeError, OSError):
                # graceful fallback: widget/signal may be torn down
                pass
        if not logged and callable(self.log_to_audit):
            try:
                if is_main or hasattr(self.log_to_audit, "_mock_name"):
                    if is_debug:
                        try:
                            self.log_to_audit(message, is_debug=True)
                        except TypeError:
                            self.log_to_audit(message)
                    else:
                        self.log_to_audit(message)
                else:
                    from utils.qt_dispatch import run_on_main_thread

                    def _deliver(msg=message, dbg=is_debug):
                        if dbg:
                            try:
                                self.log_to_audit(msg, is_debug=True)
                            except TypeError:
                                self.log_to_audit(msg)
                        else:
                            self.log_to_audit(msg)

                    run_on_main_thread(_deliver)
                logged = True
            except (RuntimeError, TypeError, AttributeError, OSError):
                # graceful fallback: fall through to audit_signal / file_logger
                pass
        if not logged and self.audit_signal is not None and hasattr(self.audit_signal, "emit"):
            try:
                self.audit_signal.emit(message)
                logged = True
            except (RuntimeError, TypeError, AttributeError, OSError):
                # graceful fallback: fall through to file_logger
                pass
        if self.file_logger is not None and hasattr(self.file_logger, "info"):
            try:
                self.file_logger.info(message)
            except (RuntimeError, TypeError, AttributeError, OSError):
                # graceful fallback: file logger stream closed
                pass

    def get_config(self, key: str, default: Any = None) -> Any:
        """Safe config lookup with fallback per Zero-Trust Invariant 4."""
        if isinstance(self.config, dict):
            return self.config.get(key, default)
        return default


class ContextAwareTabMixin:
    """Shared DashboardContext property/setter mixin for dashboard tab classes."""

    def _extra_context_kwargs(self) -> Dict[str, Any]:
        """Hook for tab subclasses to customize fallback DashboardContext fields."""
        return {}

    @property
    def context(self) -> DashboardContext:
        """Return the shared DashboardContext, falling back to legacy attributes if ctx is unset."""
        ctx = getattr(self, "ctx", None)
        if ctx is not None:
            return ctx
        restore_fn = getattr(self, "restore_chat_input", None)
        if restore_fn is None and hasattr(self, "txt_input"):
            restore_fn = lambda text: self.txt_input.setPlainText(text)
        switch_fn = getattr(self, "switch_tab", None)
        if switch_fn is None and hasattr(self, "tabs"):
            switch_fn = lambda index: self.tabs.setCurrentIndex(index)
        kwargs: Dict[str, Any] = {
            "controller": getattr(self, "controller", None),
            "file_logger": getattr(self, "file_logger", None),
            "log_to_audit": getattr(self, "log_to_audit", None),
            "audit_signal": getattr(self, "audit_signal", None),
            "config": getattr(self, "config", {}),
            "restore_chat_input": restore_fn,
            "switch_tab": switch_fn,
        }
        extra = self._extra_context_kwargs()
        if isinstance(extra, dict):
            kwargs.update(extra)
        return DashboardContext(**kwargs)

    @context.setter
    def context(self, value: DashboardContext) -> None:
        self.ctx = value
