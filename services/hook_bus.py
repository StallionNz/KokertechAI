"""services.hook_bus — Event-driven lifecycle hook bus for plugin execution [REW-10]."""
from __future__ import annotations

from typing import Callable, List, Optional

from logging_config import get_logger

logger = get_logger(name="HookBus")


class HookBus:
    """Event-driven lifecycle hook bus for plugin execution [REW-10].

    Supports before_execute and after_execute lifecycle callbacks.
    Callbacks can inspect parameters, enforce security boundaries, modify outputs,
    or record telemetry.
    """

    def __init__(self) -> None:
        self._before_hooks: List[Callable[[str, dict], Optional[str]]] = []
        self._after_hooks: List[Callable[[str, dict, str, bool, int], Optional[str]]] = []

    def register_before(self, hook: Callable[[str, dict], Optional[str]]) -> None:
        """Register a pre-execution hook.

        Signature: hook(action: str, intent_json: dict) -> Optional[str].
        If a hook returns a non-None string, tool execution is aborted and that
        string is returned directly to the caller (short-circuit / security guard).
        """
        if hook not in self._before_hooks:
            self._before_hooks.append(hook)

    def register_after(self, hook: Callable[[str, dict, str, bool, int], Optional[str]]) -> None:
        """Register a post-execution hook.

        Signature: hook(action: str, intent_json: dict, result: str, success: bool, elapsed_ms: int) -> Optional[str].
        If a hook returns a non-None string, that string replaces the execution result.
        """
        if hook not in self._after_hooks:
            self._after_hooks.append(hook)

    def run_before(self, action: str, intent_json: dict) -> Optional[str]:
        """Run all before-execution hooks sequentially."""
        for hook in self._before_hooks:
            try:
                abort_res = hook(action, intent_json)
                if abort_res is not None:
                    return str(abort_res)
            except (OSError, ValueError, RuntimeError, TypeError, KeyError) as exc:
                logger.warning(f"HookBus before_execute hook failed for '{action}': {exc}")
        return None

    def run_after(
        self, action: str, intent_json: dict, result: str, success: bool, elapsed_ms: int
    ) -> str:
        """Run all after-execution hooks sequentially."""
        current_res = result
        for hook in self._after_hooks:
            try:
                mod_res = hook(action, intent_json, current_res, success, elapsed_ms)
                if mod_res is not None:
                    current_res = str(mod_res)
            except (OSError, ValueError, RuntimeError, TypeError, KeyError) as exc:
                logger.warning(f"HookBus after_execute hook failed for '{action}': {exc}")
        return current_res

    def clear(self) -> None:
        """Reset all registered hooks."""
        self._before_hooks.clear()
        self._after_hooks.clear()


def workspace_containment_hook(action: str, intent_json: dict) -> Optional[str]:
    """Pre-execution security hook enforcing workspace containment [REW-10].

    Inspects path-bearing parameters in tool calls ('path', 'filepath', 'file_path',
    'target_dir', 'source', 'destination', 'src', 'dst').
    Rejects operations attempting to escape WORKSPACE_DIR or target the root itself
    for destructive actions.
    """
    import os
    from config import WORKSPACE_DIR, is_within_workspace

    path_keys = ("file_path", "filepath", "path", "target_dir", "source", "destination", "src", "dst")
    for key in path_keys:
        val = intent_json.get(key)
        if isinstance(val, str) and val.strip():
            abs_val = os.path.abspath(os.path.join(WORKSPACE_DIR, val)) if not os.path.isabs(val) else os.path.abspath(val)
            if not is_within_workspace(abs_val, WORKSPACE_DIR):
                return f"[ERROR] Workspace containment violation: Path '{val}' is outside workspace."
            if action.lower() in ("delete_file", "delete_folder", "remove_file") and os.path.normcase(abs_val) == os.path.normcase(os.path.abspath(WORKSPACE_DIR)):
                return "[ERROR] Workspace containment violation: Cannot target workspace root for deletion."
    return None

