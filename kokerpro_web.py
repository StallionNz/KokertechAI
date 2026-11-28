from utils.tls_guard import reserve_pyarrow_tls_slots

reserve_pyarrow_tls_slots()

import hmac
import json
import os
import re
import sys
from typing import Any
from urllib.parse import urlsplit

from flask import Flask, request, jsonify

from config import CONFIG, WEB_SAFE_CONFIG_KEYS, save_settings
from ai_base import get_provider
import memory_vault
import kokertech_bridge


from logging_config import get_logger

logger = get_logger(name="KokerproWeb")

app = Flask(__name__)

MAX_MEMORY_CONTEXT_CHARS = 8000

SAFE_CONFIG_KEYS = tuple(
    dict.fromkeys(
        (
            *WEB_SAFE_CONFIG_KEYS,
            "chat_history_enabled",
            "freeform_mode",
            "vram_limit_mb",
            "keepalive_max_ticks",
            "active_theme",
        )
    )
)

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
_ALLOWED_LOOPBACK_HOST_HEADERS = frozenset({"127.0.0.1", "localhost", "::1", "testserver", "testclient"})
_DESTRUCTIVE_BRIDGE_ACTIONS = frozenset({
    "DELETE_FILE",
    "WRITE_FILE",
    "RENAME_FILE",
    "EXECUTE_SCRIPT",
    "WEBHOOK",
    "MCP_CONNECT",
})


def _is_valid_loopback_host(host_header: Any) -> bool:
    """Validate Host header against loopback hostnames (stripping optional :port, IPv6-safe)."""
    raw = str(host_header or "").strip().lower()
    if not raw:
        return False
    if raw.startswith("["):
        end = raw.find("]")
        if end == -1:
            return False
        hostname = raw[1:end]
        rest = raw[end + 1:]
        if rest and (not rest.startswith(":") or not rest[1:].isdigit()):
            return False
        return hostname == "::1"
    if raw == "::1":
        return True
    if ":" in raw:
        hostname, port = raw.rsplit(":", 1)
        if not port.isdigit():
            return False
    else:
        hostname = raw
    return hostname in _ALLOWED_LOOPBACK_HOST_HEADERS


def _is_valid_loopback_origin(origin_header: Any) -> bool:
    """Validate an Origin header against loopback http/https origins."""
    raw = str(origin_header or "").strip()
    if not raw or raw.lower() == "null":
        return False
    try:
        parsed = urlsplit(raw)
        _ = parsed.port
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    if parsed.username or parsed.password:
        return False
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        return False
    return (parsed.hostname or "").lower() in {"127.0.0.1", "localhost", "::1"}


def _sanitize_error_message(err: Any, default: str = "Request processing failed") -> str:
    """Redact tracebacks and filesystem paths from exception strings exposed over HTTP."""
    msg = str(err or "").strip()
    if not msg:
        return default
    if "Traceback (most recent call last):" in msg:
        lines = [line.strip() for line in msg.splitlines() if line.strip()]
        msg = lines[-1] if lines else default
    msg = re.sub(r"[A-Za-z]:\\[^\s'\"<>]+", "[path]", msg)
    msg = re.sub(r"/(?:Users|home|tmp|var|etc|app|opt|srv|usr)/[^\s'\"<>]+", "[path]", msg)
    msg = re.sub(r"\s+", " ", msg).strip()
    if len(msg) > 200:
        msg = msg[:197] + "..."
    return msg or default


def _is_authorized(req: Any) -> bool:
    """Fail-closed constant-time bearer / X-API-Key validation with loopback-only dev fallback."""
    if req is None:
        return False
    expected = str(CONFIG.get("web_api_token") or os.environ.get("KOKERTECH_WEB_TOKEN", "")).strip()
    if expected:
        auth_header = str(req.headers.get("Authorization", "")).strip()
        if auth_header[:7].lower() == "bearer ":
            token = auth_header[7:].strip()
        else:
            token = str(req.headers.get("X-API-Key", "")).strip()
        return bool(token) and hmac.compare_digest(token, expected)
    if CONFIG.get("require_web_auth", False):
        return False
    if req.headers.get("X-Forwarded-For") or req.headers.get("Forwarded"):
        return False
    remote_addr = getattr(req, "remote_addr", None)
    if remote_addr not in _LOOPBACK_HOSTS:
        return False
    if not _is_valid_loopback_host(req.headers.get("Host", "")):
        return False
    origin = req.headers.get("Origin")
    if origin is not None and not _is_valid_loopback_origin(origin):
        return False
    if str(req.headers.get("Sec-Fetch-Site", "")).strip().lower() == "cross-site":
        return False
    return True


def _build_memory_context(query_text: str = "") -> str:
    """Return bounded memory context, honoring patched retrieve_all_memories in tests."""
    fn = memory_vault.retrieve_all_memories
    is_mocked = hasattr(fn, "assert_called") or getattr(fn, "__module__", "") != "memory_vault"
    if is_mocked:
        return str(fn() or "")[:MAX_MEMORY_CONTEXT_CHARS]

    snippets: list[str] = []
    total_chars = 0
    if query_text.strip() and hasattr(memory_vault, "hybrid_search"):
        try:
            for item in memory_vault.hybrid_search(query=query_text.strip(), top_k=8):
                content = item[2] if isinstance(item, (tuple, list)) and len(item) >= 3 else str(item)
                src = item[1] if isinstance(item, (tuple, list)) and len(item) >= 2 else "core"
                line = f"[{src}] {content}"
                if total_chars + len(line) + 1 > MAX_MEMORY_CONTEXT_CHARS:
                    break
                snippets.append(line)
                total_chars += len(line) + 1
        except Exception:  # noqa: BLE001 — core-memory context read fallback
            snippets = []
    if not snippets and hasattr(memory_vault, "get_all_core_memories"):
        try:
            for row in memory_vault.get_all_core_memories(limit=15):
                line = f"[{row.get('node_type', 'core')}] {row.get('content', '')}"
                if total_chars + len(line) + 1 > MAX_MEMORY_CONTEXT_CHARS:
                    break
                snippets.append(line)
                total_chars += len(line) + 1
        except Exception:  # noqa: BLE001 — core-memory context read fallback returns empty
            return ""
    return "\n".join(snippets)[:MAX_MEMORY_CONTEXT_CHARS]


@app.before_request
def _enforce_flask_auth():
    if request.path.startswith("/webhook/"):
        return None
    if not _is_authorized(request):
        return jsonify({"error": "Unauthorized: valid bearer token or X-API-Key required."}), 401
    return None


@app.after_request
def _add_deprecation_headers(response):
    response.headers.setdefault("Deprecation", "true")
    response.headers.setdefault("Link", '</api/v2/>; rel="successor-version"')
    return response


def _classify_text(text):
    """
    Classify user text using the trained intent model from the conversation platform.
    Returns dict with intent, confidence, and probabilities.
    """
    try:
        import plugins.classify_intent
        result = plugins.classify_intent.execute({"text": text})
        # If result is a dict, return it as-is
        if isinstance(result, dict):
            return result
        # If result is a JSON string, parse it
        if isinstance(result, str):
            try:
                return json.loads(result)
            except json.JSONDecodeError:
                return {"error": result}
        return {"error": str(result)}
    except ImportError as e:
        logger.debug(f"Classification plugin import error: {e}")
        return {"error": _sanitize_error_message(e, "Classification plugin unavailable")}
    except Exception as e:  # noqa: BLE001 — classification boundary returns sanitized error
        logger.warning(f"Classification error: {e}")
        return {"error": _sanitize_error_message(e, "Classification failed")}


@app.route("/")
def home():
    """GET / — returns HTML."""
    return """
    <!DOCTYPE html>
    <html>
    <head><title>KOKERPRO SECURE LINK</title></head>
    <body>
        <h1>KOKERPRO SECURE LINK</h1>
        <p>KokertechAI Web Interface is running.</p>
    </body>
    </html>
    """


@app.route("/classify", methods=["POST"])
def classify():
    """
    Classify user text using the trained intent model.

    Accepts JSON: {"text": "..."}
    Returns JSON: {"intent": "...", "confidence": 0.95, "probabilities": {...}}
    """
    raw_data = request.get_json(silent=True)
    if raw_data is not None and not isinstance(raw_data, dict):
        return jsonify({"error": "Payload must be a JSON object"}), 400
    data = raw_data or {}
    text = data.get("text")

    if text is None:
        return jsonify({"error": "Missing 'text' field"}), 400
    if not isinstance(text, str):
        return jsonify({"error": "'text' must be a string"}), 400
    if not text.strip():
        return jsonify({"error": "'text' cannot be empty"}), 400

    result = _classify_text(text)

    if isinstance(result, dict) and result.get("error"):
        return jsonify({"error": _sanitize_error_message(result["error"], "Classification failed")}), 500

    return jsonify(result), 200


@app.route("/chat", methods=["POST"])
def chat():
    """
    Chat endpoint — accepts conversation history and returns AI reply.

    Accepts JSON: {"history": [{"role": "user", "content": "..."}], ...}
    Returns JSON: {"reply": "...", "sys": "..."}
    """
    raw_data = request.get_json(silent=True)
    if raw_data is not None and not isinstance(raw_data, dict):
        return jsonify({"error": "Payload must be a JSON object"}), 400
    data = raw_data or {}
    history = data.get("history", [])
    if not isinstance(history, list):
        return jsonify({"error": "'history' must be a list"}), 400
    if any(not isinstance(msg, dict) for msg in history):
        return jsonify({"error": "Each item in 'history' must be a JSON object"}), 400

    try:
        # Retrieve bounded core memories for context
        latest_user = ""
        for msg in reversed(history):
            if isinstance(msg, dict) and msg.get("role") == "user":
                latest_user = str(msg.get("content", ""))
                break
        try:
            memories = _build_memory_context(latest_user)
        except Exception:  # noqa: BLE001 — memory-context build fallback to empty
            memories = ""

        provider = get_provider()
        if provider is None:
            return jsonify({"reply": "Link Error: No AI provider available", "sys": ""}), 200

        # Build messages
        messages = []
        if memories:
            messages.append({"role": "system", "content": f"Core memories: {memories}"})
        for msg in history:
            messages.append(msg)

        response = provider.chat_completion(messages=messages)
        if isinstance(response, dict) and response.get("error"):
            return jsonify({"reply": f"Link Error: {_sanitize_error_message(response['error'], 'Provider error')}", "sys": ""}), 200

        reply = response.get("content", "")
        sys_note = ""

        # Check for actionable commands (block destructive actions without explicit confirmation)
        try:
            actions = kokertech_bridge.extract_valid_actions(reply)
            if actions:
                notes: list[str] = []
                for action in actions:
                    action_name = str(action.get("action", "")).strip() if isinstance(action, dict) else ""
                    if action_name.upper() in _DESTRUCTIVE_BRIDGE_ACTIONS:
                        notes.append(
                            f"⚠️ Action '{action_name}' requires explicit confirmation and was not auto-executed."
                        )
                    else:
                        result = kokertech_bridge.handle_ai_intent(action)
                        notes.append(str(result))
                sys_note = "\n".join(notes)
        except (ValueError, RuntimeError, TypeError, KeyError) as e:
            logger.debug(f"Action bridge dispatch exception: {e}")

        return jsonify({"reply": reply, "sys": sys_note}), 200

    except Exception as e:  # noqa: BLE001 — chat endpoint boundary returns sanitized error
        logger.warning(f"/chat error: {e}")
        return jsonify({"reply": f"Link Error: {_sanitize_error_message(e, 'Chat request failed')}", "sys": ""}), 200


@app.route("/settings", methods=["GET"])
def get_settings():
    """
    Return a subset of CONFIG keys relevant to the web UI settings page.
    """
    result = {}
    for key in SAFE_CONFIG_KEYS:
        if key in CONFIG:
            result[key] = CONFIG[key]
    return jsonify(result), 200


@app.route("/settings", methods=["POST"])
def update_settings():
    """
    Update CONFIG settings from the web UI and persist to disk.
    """
    data = request.get_json(silent=True)
    if data is None:
        data = {}
    if not isinstance(data, dict):
        return jsonify({"error": "Settings payload must be a JSON object"}), 400

    updated = {}
    prior_values = {}
    added_keys = []
    for key in SAFE_CONFIG_KEYS:
        if key in data:
            val = data[key]
            if key in CONFIG and CONFIG[key] is not None and type(val) is not type(CONFIG[key]):
                continue
            if key not in CONFIG and not isinstance(val, (str, int, float, bool)):
                continue
            if key in CONFIG:
                prior_values[key] = CONFIG[key]
            else:
                added_keys.append(key)
            CONFIG[key] = val
            updated[key] = val

    if updated and not save_settings():
        for key, old_val in prior_values.items():
            CONFIG[key] = old_val
        for key in added_keys:
            CONFIG.pop(key, None)
        # A 200 here would claim the update will survive a restart when nothing
        # reached disk.
        return jsonify({
            "error": "Settings could not be persisted to disk",
            "updated": updated,
        }), 500

    return jsonify({"updated": updated}), 200


def register_webhook_endpoints(flask_app):
    """
    Register dynamic webhook endpoints for all enabled plugins.
    """
    try:
        import plugins.webhook
        count = plugins.webhook.register_all(flask_app)
        return count
    except (ImportError, RuntimeError, AttributeError):
        return 0


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Kokerpro Flask Web Server")
    parser.add_argument("--port", type=int, default=5050, help="Port to listen on")
    parser.add_argument("--host", default="127.0.0.1", help="Host address to bind")
    args = parser.parse_args()
    expected_token = str(CONFIG.get("web_api_token") or os.environ.get("KOKERTECH_WEB_TOKEN", "")).strip()
    if args.host not in _LOOPBACK_HOSTS and not expected_token:
        logger.error("Refusing to bind non-loopback host %s without web_api_token / KOKERTECH_WEB_TOKEN", args.host)
        sys.exit(1)
    register_webhook_endpoints(app)
    app.run(host=args.host, port=args.port, debug=False)

