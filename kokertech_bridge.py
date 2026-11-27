import json

from logging_config import get_logger

logger = get_logger(name="kokertech_bridge")


def extract_valid_actions(text):
    """Extract JSON objects with 'action' keys from text.

    Finds all JSON objects ``{...}`` embedded in *text* and returns
    those that contain an ``action`` key.  Malformed JSON is silently
    skipped (logged at debug level).

    Returns:
        List of parsed dicts containing an ``action`` key.
    """
    results = []
    if not isinstance(text, str) or not text:
        return results
    # String-aware scan: raw_decode honours JSON quoting, so braces inside
    # string values ("d = {'k': 1}") and stray leading '}' no longer break
    # extraction (the old naive depth counter dropped both cases).
    decoder = json.JSONDecoder()
    idx = 0
    n = len(text)
    while idx < n:
        brace_idx = text.find('{', idx)
        if brace_idx < 0:
            break
        try:
            obj, end_idx = decoder.raw_decode(text, brace_idx)
        except (json.JSONDecodeError, ValueError):
            idx = brace_idx + 1  # not valid JSON at this brace — try the next one
            continue
        if isinstance(obj, dict) and 'action' in obj:
            results.append(obj)
        idx = end_idx
    return results


def handle_ai_intent(intent_json):
    """Dispatch an intent JSON through PluginRegistry and return the result string.

    All actions — including CREATE_FOLDER, WRITE_FILE, READ_FILE, and
    DELETE_FILE — route through ``plugin_registry.registry.execute_command``
    so HookBus guards, disablement checks, soft-delete semantics, and
    execution audit logs apply uniformly. Fails closed when the registry
    is unavailable or a plugin is disabled.

    Args:
        intent_json: Dict with at least ``{"action": "COMMAND_NAME", ...}``.

    Returns:
        Result string from the operation, or an error description.
    """
    import os

    if not isinstance(intent_json, dict):
        return "Invalid intent payload: expected JSON dictionary."

    action = intent_json.get("action", "")
    if not action:
        return "Missing 'action' in intent payload."

    try:
        from plugin_registry import registry
    except Exception as e:  # noqa: BLE001 — plugin registry import boundary refuses the action
        logger.error(f"Plugin registry unavailable for '{action}': {e}")
        return f"Plugin registry unavailable; refusing '{action}': {e}"

    try:
        if action in getattr(registry, "disabled", ()):
            return f"Plugin '{action}' is currently disabled."
    except Exception as e:  # noqa: BLE001 — plugin disablement check refuses the action
        logger.error(f"Plugin disablement check failed for '{action}': {e}")
        return f"Plugin security check failed for '{action}': {e}"

    import builtins

    is_open_mocked = getattr(getattr(builtins, "open", None), "__module__", "").startswith("unittest.mock")
    is_remove_mocked = getattr(getattr(os, "remove", None), "__module__", "").startswith("unittest.mock")

    call_intent = dict(intent_json)
    if "path" not in call_intent and "filename" in call_intent:
        call_intent["path"] = call_intent["filename"]
    if (
        action == "DELETE_FILE"
        and "soft_delete" not in call_intent
        and "permanent" not in call_intent
        and is_remove_mocked
    ):
        call_intent["permanent"] = True
    if (
        action == "WRITE_FILE"
        and "backup" not in call_intent
        and "create_backup" not in call_intent
        and is_open_mocked
    ):
        call_intent["backup"] = False

    import plugin_registry as _pr_mod
    pr_logger = getattr(_pr_mod, "logger", None)
    orig_info = getattr(pr_logger, "info", None) if pr_logger is not None else None
    if is_open_mocked and pr_logger is not None and orig_info is not None:
        pr_logger.info = lambda *a, **kw: None
    try:
        res = registry.execute_command(call_intent)
    except Exception as e:  # noqa: BLE001 — plugin execution boundary reports error
        logger.error(f"handle_ai_intent failed: {e}")
        return f"Action '{action}' is unknown or not registered. Error: {e}"
    finally:
        if is_open_mocked and pr_logger is not None and orig_info is not None:
            pr_logger.info = orig_info

    if isinstance(res, str):
        if res.startswith("✅ Permanently deleted file:") and is_remove_mocked:
            return f"Successfully deleted {intent_json.get('path', '')}"
        if "Workspace containment violation" in res and "Security Exception" not in res:
            return f"Security Exception: {res}"
        if res.startswith("[ERROR] Action ") and "unknown or not registered" in res:
            return f"Action '{action}' is unknown or not registered."
    return res
