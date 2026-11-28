"""
plugins/webhook.py — Webhook Triggers for Plugins.

Exposes a WEBHOOK command and manages dynamic POST endpoints on the
Flask web server (kokerpro_web.py). Each enabled plugin gets a
/webhook/<command_name> endpoint that accepts JSON payloads and
dispatches to the plugin's execute() function.

Sprint 5 backlog item (Feature suggestion #17).

Usage (HTTP POST):
    POST /webhook/SEARCH_WEB
    Content-Type: application/json
    {"query": "AI news today"}

Returns:
    {"ok": true, "result": "..."} on success
    {"ok": false, "error": "..."} on error
"""

import hmac
import json
import os
import threading

from logging_config import get_logger

logger = get_logger(name="WebhookPlugin")

PLUGIN_METADATA = {
    "name": "Webhook Triggers",
    "description": "Exposes plugins as HTTP POST webhook endpoints on the Flask web server for external integrations",
    "version": "1.0.0",
    "tags": ["webhook", "http", "integration", "automation"],
    "author": "KokertechAI",
    "requires": ["flask"],
    "permissions": ['network'],
}

COMMAND_NAME = "WEBHOOK"
SCHEMA = {
    "action": "WEBHOOK",
    "target": "<plugin_command_name to trigger>",
    "payload": {"<key>": "<value>"},
    "webhook_url": "<optional: /webhook/TARGET_URL>"
}


# ── Webhook endpoint registry ──────────────────────────────────────
# Maps command_name -> {"func": callable, "schema": dict, "metadata": dict}
_registered_webhooks = {}
_registration_lock = threading.Lock()


def _authorize_webhook_request(headers) -> tuple[bool, int, str]:
    """Fail-closed bearer / X-API-Key authentication for webhook endpoints."""
    from config import CONFIG

    expected = str(CONFIG.get("web_api_token") or os.environ.get("KOKERTECH_WEB_TOKEN", "")).strip()
    if not expected:
        return (
            False,
            403,
            "Forbidden: web_api_token or KOKERTECH_WEB_TOKEN must be configured for webhook endpoints",
        )
    auth_header = str(headers.get("Authorization", "")).strip()
    if auth_header[:7].lower() == "bearer ":
        token = auth_header[7:].strip()
    else:
        token = str(headers.get("X-API-Key", "")).strip()
    if not token or not hmac.compare_digest(token, expected):
        return (False, 401, "Unauthorized: invalid or missing bearer token")
    return (True, 200, "")


def _coerce_json_result(res):
    """Return res if JSON-serializable, otherwise coerce via str(res)."""
    if isinstance(res, (str, int, float, bool)) or res is None:
        return res
    try:
        json.dumps(res)
        return res
    except (TypeError, ValueError, OverflowError):
        return str(res)


def register_all(flask_app):
    """Register webhook POST endpoints for all enabled plugins on the given Flask app.

    Scans the plugin registry for available commands and creates a
    ``/webhook/<command_name>`` endpoint for each one.

    Args:
        flask_app: A Flask application instance (from kokerpro_web.py).
    """
    try:
        import plugin_registry
    except ImportError:
        logger.warning("Plugin registry not available — skipping webhook registration")
        return

    pr = plugin_registry.registry
    registered = 0

    with _registration_lock:
        _registered_webhooks.clear()

        for cmd in sorted(pr.plugins.keys()):
            if str(cmd).upper() == "WEBHOOK":
                continue
            if not pr.is_enabled(cmd):
                continue

            # Build schema info from registry
            schema = pr.schemas.get(cmd, {})
            meta = pr.metadata.get(cmd, {})
            plugin_fn = pr.plugins[cmd]

            _registered_webhooks[cmd] = {
                "func": plugin_fn,
                "schema": schema,
                "metadata": meta,
            }

            # Register the Flask route inline
            _register_route(flask_app, cmd, plugin_fn)
            registered += 1

        if registered:
            logger.info(f"Registered {registered} webhook endpoints for plugins")

    return registered


def _register_route(app, cmd, plugin_fn):
    """Add a POST /webhook/<cmd> route to the Flask app for this plugin.

    The route:
      - Accepts JSON payload
      - Calls plugin_fn.execute(payload)
      - Returns JSON result
    """
    import functools

    wrapper_target = getattr(plugin_fn, "execute", plugin_fn) if (hasattr(plugin_fn, "execute") or callable(plugin_fn)) else (lambda: None)

    @app.route(f"/webhook/{cmd}", methods=["POST"], endpoint=f"webhook_{cmd}")
    @functools.wraps(wrapper_target)
    def _webhook_handler():
        from flask import request, jsonify
        import plugin_registry
        pr = plugin_registry.registry

        authed, auth_status, auth_err = _authorize_webhook_request(request.headers)
        if not authed:
            return jsonify({"ok": False, "command": cmd, "error": auth_err}), auth_status

        if str(cmd).upper() == "WEBHOOK":
            return jsonify({"ok": False, "command": cmd, "error": "Recursive WEBHOOK invocation is forbidden"}), 403

        if not pr.is_enabled(cmd):
            return jsonify({"ok": False, "command": cmd, "error": f"Plugin '{cmd}' is disabled"}), 403

        raw_body = request.get_data() or b""
        if not raw_body.strip():
            payload = {}
        else:
            try:
                payload = json.loads(raw_body.decode("utf-8"))
            except (ValueError, TypeError, UnicodeDecodeError) as e:
                return jsonify({"ok": False, "command": cmd, "error": f"Invalid JSON payload: {e}"}), 400
        if not isinstance(payload, dict):
            return jsonify({"ok": False, "command": cmd, "error": "JSON payload must be a dictionary"}), 400

        try:
            result = pr.execute_command({**payload, "action": cmd})
            if plugin_registry.result_indicates_failure(result):
                return jsonify({"ok": False, "command": cmd, "error": str(result)}), 500
            return jsonify({"ok": True, "command": cmd, "result": _coerce_json_result(result)})
        except (OSError, ValueError, RuntimeError, TypeError, KeyError) as e:
            logger.error(f"Webhook /webhook/{cmd} execution failed: {e}")
            return jsonify({"ok": False, "command": cmd, "error": str(e)}), 500

    # Store the endpoint name for discovery
    _webhook_handler.__webhook_cmd__ = cmd


def list_endpoints():
    """Return a list of registered webhook endpoints.

    Returns:
        list of dicts: [{cmd, name, description, schema}, ...]
    """
    with _registration_lock:
        return [
            {
                "cmd": cmd,
                "name": info["metadata"].get("name", cmd),
                "description": info["metadata"].get("description", ""),
                "schema": info["schema"],
            }
            for cmd, info in sorted(_registered_webhooks.items())
        ]


def unregister_all(flask_app):
    """Remove all webhook routes from the Flask app.

    Flask doesn't natively support route removal, so this clears the
    internal registry and logs that webhook endpoints are no longer valid.
    """
    with _registration_lock:
        count = len(_registered_webhooks)
        _registered_webhooks.clear()
        logger.info(f"Unregistered {count} webhook endpoints")


# ── Plugin execute function ────────────────────────────────────────


def execute(intent_json):
    """Trigger a plugin via the WEBHOOK command.

    This is the interface through which the AI can manually invoke
    a webhook-style plugin dispatch. It can also be used to trigger
    any enabled plugin by name from the chat interface.

    intent_json keys:
        target   – The command name of the plugin to trigger (required).
        payload  – Dict of parameters to pass to the plugin's execute() (optional).

    Returns:
        str: Result of the triggered plugin, or error description.
    """
    target = str(intent_json.get("target") or "").upper().strip()
    payload = intent_json.get("payload", {})

    if not target:
        return "❌ Missing 'target' parameter — specify a plugin command name (e.g. SEARCH_WEB)"

    if not isinstance(payload, dict):
        return "❌ 'payload' must be a JSON dictionary of parameters"

    # Resolve from the live plugin registry
    try:
        import plugin_registry
        pr = plugin_registry.registry
    except ImportError:
        return "❌ Plugin registry not available"

    if target == "WEBHOOK":
        return "❌ Recursive WEBHOOK invocation is forbidden."

    if target not in pr.plugins:
        available = ", ".join(sorted(pr.plugins.keys()))
        return f"❌ Unknown plugin '{target}'. Available: {available}"

    if not pr.is_enabled(target):
        return f"❌ Plugin '{target}' is disabled — enable it in the Plugins tab first"

    try:
        result = pr.execute_command({**payload, "action": target})
        if plugin_registry.result_indicates_failure(result):
            return f"❌ Webhook target '{target}' failed: {result}"
        logger.info(f"WEBHOOK -> {target}: executed via AI command")
        return f"✅ Webhook triggered '{target}': {result}"
    except (OSError, ValueError, RuntimeError, TypeError, KeyError) as e:
        logger.error(f"WEBHOOK -> {target} failed: {e}")
        return f"❌ Webhook '{target}' failed: {e}"


def register_fastapi(fastapi_app):
    """Register webhook POST endpoints for all enabled plugins on the given FastAPI app.

    Creates an APIRouter with prefix /webhook and registers a POST route for each
    enabled plugin command.
    """
    try:
        from fastapi import APIRouter, Request
        from fastapi.responses import JSONResponse
    except ImportError:
        logger.warning("FastAPI not available — skipping FastAPI webhook registration")
        return None

    try:
        import plugin_registry
    except ImportError:
        logger.warning("Plugin registry not available — skipping webhook registration")
        return None

    pr = plugin_registry.registry
    router = APIRouter(prefix="/webhook", tags=["webhooks"])
    registered = 0

    with _registration_lock:
        for cmd in sorted(pr.plugins.keys()):
            if str(cmd).upper() == "WEBHOOK":
                continue
            if not pr.is_enabled(cmd):
                continue

            def _make_handler(command_name):
                async def _handler(request: Request):
                    authed, auth_status, auth_err = _authorize_webhook_request(request.headers)
                    if not authed:
                        return JSONResponse(
                            {"ok": False, "command": command_name, "error": auth_err},
                            status_code=auth_status,
                        )

                    if str(command_name).upper() == "WEBHOOK":
                        return JSONResponse(
                            {"ok": False, "command": command_name, "error": "Recursive WEBHOOK invocation is forbidden"},
                            status_code=403,
                        )

                    if not pr.is_enabled(command_name):
                        return JSONResponse(
                            {"ok": False, "command": command_name, "error": f"Plugin '{command_name}' is disabled"},
                            status_code=403,
                        )

                    raw_body = await request.body()
                    if not raw_body.strip():
                        payload = {}
                    else:
                        try:
                            payload = json.loads(raw_body.decode("utf-8"))
                        except (ValueError, UnicodeDecodeError) as exc:
                            return JSONResponse(
                                {"ok": False, "command": command_name, "error": f"Invalid JSON payload: {exc}"},
                                status_code=400,
                            )

                    if not isinstance(payload, dict):
                        return JSONResponse(
                            {"ok": False, "command": command_name, "error": "JSON payload must be a dictionary"},
                            status_code=400,
                        )

                    try:
                        res = pr.execute_command({**payload, "action": command_name})
                        if plugin_registry.result_indicates_failure(res):
                            return JSONResponse(
                                {"ok": False, "command": command_name, "error": str(res)},
                                status_code=500,
                            )
                        return JSONResponse({"ok": True, "command": command_name, "result": _coerce_json_result(res)})
                    except (OSError, ValueError, RuntimeError, TypeError, KeyError) as exc:
                        logger.error(f"Webhook /webhook/{command_name} execution failed: {exc}")
                        return JSONResponse({"ok": False, "command": command_name, "error": str(exc)}, status_code=500)
                return _handler

            router.add_api_route(
                f"/{cmd}",
                _make_handler(cmd),
                methods=["POST"],
                summary=f"Webhook for {cmd}",
            )
            if cmd.lower() != cmd:
                router.add_api_route(
                    f"/{cmd.lower()}",
                    _make_handler(cmd),
                    methods=["POST"],
                    include_in_schema=False,
                )
            registered += 1

    if fastapi_app is not None:
        fastapi_app.include_router(router)
    logger.info(f"Registered {registered} FastAPI webhook endpoints")
    return router
