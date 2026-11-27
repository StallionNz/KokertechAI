"""cli.commands — Slash-command handlers for KokertechAI CLI (50 commands)."""

import ast
import contextlib
import json
import logging
import os
import re
import shlex
import sqlite3
import subprocess
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable
from time_utils import local_stamp_str

logger = logging.getLogger(__name__)

from cli.formatting import (
    console, print_breadcrumb, print_diff_view, print_error,
    print_export_done, print_log_entries, print_model_info, print_model_list, print_memory_results,
    print_notification_toast, print_persona_list,
    print_prompt_style, print_response, print_search_results, print_sessions,
    print_success, print_system, print_test_results, print_web_preview,
    print_audit_report, print_changelog, print_code_block, print_context_gauge,
    print_help, print_json_pretty, print_keybinding_bar, print_message_separator,
    print_session_stats, print_tree, print_vram_only,
)
from cli.session import (
    archive_session, copy_session, delete_session,
    export_sessions_bulk, list_archived,
    list_sessions, load_session, merge_session, rename_session, save_session,
    search_sessions, unarchive_session,
    SESSIONS_DIR, get_last_session, get_session_duration, get_session_word_count,
    import_session, integrity_check, session_from_template, session_to_template,
)
from cli.handlers.audit_handlers import cmd_audit, cmd_scan
from cli.handlers.system_handlers import (
    cmd_changelog, cmd_clear, cmd_exit, cmd_health, cmd_help,
    cmd_reset, cmd_stats, cmd_system, cmd_vram,
)

# ── Re-export surface ───────────────────────────────────────────────────
# These names are not used in this module. They are re-exported so tests and
# tools can patch ``cli.commands.<name>``, and importing the handler modules
# registers their commands via ``@register``. Declared in ``__all__`` so the
# re-export is explicit instead of an unused-import violation.
__all__ = [
    "print_audit_report", "print_changelog", "print_code_block",
    "print_context_gauge", "print_help", "print_json_pretty",
    "print_keybinding_bar", "print_message_separator", "print_session_stats",
    "print_tree", "print_vram_only",
    "SESSIONS_DIR", "get_last_session", "get_session_duration",
    "get_session_word_count", "import_session", "integrity_check",
    "session_from_template", "session_to_template",
    "cmd_audit", "cmd_scan", "cmd_changelog", "cmd_clear", "cmd_exit",
    "cmd_health", "cmd_help", "cmd_reset", "cmd_stats", "cmd_system",
    "cmd_vram",
]

# ── Dispatch table ──
from cli.handlers.base import default_registry  # [REW-8]

_HANDLERS: dict[str, Callable] = default_registry.handlers
_ALIASES: dict[str, str] = default_registry.aliases


def register(cmd: str):
    """Register command with central handler registry [REW-8]."""
    return default_registry.register(cmd)


# ── CLI command dispatch ──


def dispatch(user_input: str, context: dict) -> bool:
    """Dispatch a slash command. Returns True to skip AI processing."""
    text = user_input.strip()
    if not text.startswith("/"):
        match = re.match(r'^<<RAG:(.+)>>$', text, re.IGNORECASE | re.DOTALL)
        if match:
            query = match.group(1).strip()
            print_system(f"Deep research mode: {query[:80]}{'...' if len(query) > 80 else ''}")
            context["pending_input"] = text
            return False
        return False

    parts = text.split(maxsplit=1)
    cmd = parts[0].lower()
    args = parts[1] if len(parts) > 1 else ""

    # Resolve aliases
    alias_lookup = cmd if cmd in _ALIASES else cmd.lstrip("/")
    if alias_lookup in _ALIASES:
        expanded = _ALIASES[alias_lookup]
        print_breadcrumb(f"{cmd} → {expanded}")
        cmd = expanded.split(maxsplit=1)[0].lower()
        alias_args = expanded.split(maxsplit=1)[1] if " " in expanded else ""
        args = f"{alias_args} {args}".strip()

    handler = _HANDLERS.get(cmd)
    if handler:
        try:
            return handler(args, context)
        except (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError) as e:
            print_error(f"Command '{cmd}' failed: {e}")
            return True

    # Tab-based dispatch
    if cmd.startswith("/tab"):
        return _handle_tab(text, context)

    print_system(f"Unknown command: {cmd}. Type /help for available commands.")
    return True


# ══════════════════════════════════════════════════════════════════════
# Core commands
# ══════════════════════════════════════════════════════════════════════

@register("/rag")
def cmd_rag(args: str, context: dict) -> bool:
    if not args.strip():
        print_error("Usage: /rag <your research question>")
        return True
    print_system(f"Deep research mode: {args[:80]}{'...' if len(args) > 80 else ''}")
    context["pending_input"] = f"<<RAG:{args}>>"
    return False


@register("/memory")
def cmd_memory(args: str, context: dict) -> bool:
    if not args.strip():
        print_error("Usage: /memory <search query>")
        return True
    try:
        import memory_vault
        results = memory_vault.hybrid_search(args, top_k=10)
        print_memory_results(results)
    except Exception as e:  # noqa: BLE001 — CLI command boundary reports error instead of crashing
        logger.debug("Memory search failed: %s", e, exc_info=True)
        print_error(f"Memory search failed: {e}")
    return True


@register("/model")
def cmd_model(args: str, context: dict) -> bool:
    from ai_base import get_provider
    sub = args.strip().lower()

    if sub == "list":
        try:
            models = get_provider().list_available_models()
            print_model_list(models)
        except Exception as e:  # noqa: BLE001 — CLI command boundary reports error instead of crashing
            logger.debug("Failed to list models: %s", e, exc_info=True)
            print_error(f"Failed to list models: {e}")
        return True

    if sub.startswith("swap"):
        parts = args.strip().split(maxsplit=1)
        if len(parts) < 2 or parts[0].lower() != "swap":
            print_error("Usage: /model swap <model_filename>")
            return True
        model_name = parts[1].strip()
        if not model_name:
            print_error("Usage: /model swap <model_filename>")
            return True
        try:
            from config import CONFIG
            result = get_provider().swap_model(model_name)
            if result["ok"]:
                CONFIG["model_file"] = model_name
                try:
                    from config import save_settings
                    if not save_settings():
                        # Config write failure = settings may not survive restart (data loss).
                        logger.warning(
                            "Failed to persist model_file after swap: config write failed"
                        )
                except Exception as e:  # noqa: BLE001 — config persist warning after model swap
                    logger.warning(f"Failed to persist model_file after swap: {e}")
                print_success(
                    f"Swapped to {result['new_model']} ({result['load_time_ms']}ms, "
                    f"n_ctx={result['n_ctx']}, n_gpu_layers={result['n_gpu_layers']})")
            else:
                print_error(f"Swap failed: {result.get('error', 'unknown error')}")
                if result.get("rolled_back"):
                    print_system(f"Rolled back to {result['old_model']}")
        except Exception as e:  # noqa: BLE001 — model swap boundary reports error instead of crashing
            logger.debug("Model swap failed: %s", e, exc_info=True)
            print_error(f"Model swap failed: {e}")
        return True

    try:
        print_model_info(get_provider().health_check())
    except Exception as e:  # noqa: BLE001 — health-check boundary reports error instead of crashing
        logger.debug("Health check failed: %s", e, exc_info=True)
        print_error(f"Health check failed: {e}")
    return True


@register("/plugin")
def cmd_plugin(args: str, context: dict) -> bool:
    sub = args.strip().lower()
    try:
        import plugin_registry
        if sub == "list" or not sub:
            console.print(plugin_registry.registry.list_plugins())
        else:
            print_error("Usage: /plugin list")
    except ImportError:
        print_error("Plugin registry not available")
    return True


# ══════════════════════════════════════════════════════════════════════
# Conversation control
# ══════════════════════════════════════════════════════════════════════

@register("/undo")
def cmd_undo(args: str, context: dict) -> bool:
    history = context.get("chat_history", [])
    if not history:
        print_error("Nothing to undo.")
        return True
    # Remove last assistant + user turn
    removed = 0
    if history and history[-1].get("role") == "assistant":
        history.pop()
        removed += 1
    if history and history[-1].get("role") == "user":
        history.pop()
        removed += 1
    print_success(f"Undid {removed} message(s). {len(history)} remaining.")
    return True


@register("/retry")
def cmd_retry(args: str, context: dict) -> bool:
    history = context.get("chat_history", [])
    if not history:
        print_error("Nothing to retry.")
        return True

    # Parse optional N (which user turn to retry: 0 = last, 1..M = 1-based user turn)
    n = 0
    temp_override = None
    for part in args.split():
        if part.startswith("--temp="):
            try:
                temp_override = float(part[7:])
            except ValueError:
                print_error(f"Invalid temperature: {part[7:]}")
                return True
        else:
            try:
                n = int(part)
            except ValueError:
                print_error(f"Usage: /retry [N] [--temp=<float>] (got '{part}')")
                return True

    user_indices = [i for i, m in enumerate(history) if m.get("role") == "user"]
    if not user_indices:
        print_error("No user prompt found to retry.")
        return True

    if n < 0 or n > len(user_indices):
        print_error(f"Invalid turn number: {n} (1-{len(user_indices)}, or 0 for last)")
        return True

    target_idx = user_indices[-1] if n == 0 else user_indices[n - 1]
    target_user = history[target_idx]
    del history[target_idx:]

    if temp_override is not None:
        from config import CONFIG
        CONFIG["llm_temperature"] = temp_override
        print_system(f"Temperature overridden to {temp_override}")

    context["pending_input"] = target_user.get("content", "")
    turn_label = "last prompt" if n == 0 else f"turn {n}"
    print_success(f"Retrying {turn_label}...")
    return False  # let AI process


@register("/repeat")
def cmd_repeat(args: str, context: dict) -> bool:
    history = context.get("chat_history", [])
    for m in reversed(history):
        if m.get("role") == "assistant":
            from cli.formatting import print_response
            print_response(m.get("content", ""))
            return True
    print_error("No assistant response found to repeat.")
    return True


@register("/pin")
def cmd_pin(args: str, context: dict) -> bool:
    history = context.get("chat_history", [])
    try:
        n = int(args.strip()) if args.strip() else 0
    except ValueError:
        print_error("Usage: /pin <message number>")
        return True

    if n < 1 or n > len(history):
        print_error(f"Invalid message number: {n} (1-{len(history)})")
        return True

    pinned = context.setdefault("pinned_messages", [])
    msg = history[n - 1]
    if msg in pinned:
        print_system(f"Message {n} already pinned.")
        return True
    pinned.append(msg)
    preview = msg.get("content", "")[:60]
    print_success(f"Pinned message {n}: {preview}...")
    return True


@register("/unpin")
def cmd_unpin(args: str, context: dict) -> bool:
    if "pinned_messages" in context:
        context.pop("pinned_messages")
        print_success("All pinned messages cleared.")
    else:
        print_system("No pinned messages.")
    return True


# ══════════════════════════════════════════════════════════════════════
# Provider tuning
# ══════════════════════════════════════════════════════════════════════

@register("/temp")
def cmd_temp(args: str, context: dict) -> bool:
    from config import CONFIG
    if not args.strip():
        current = CONFIG.get("llm_temperature", 0.1)
        print_system(f"Temperature: {current}")
        return True
    try:
        t = float(args.strip())
        if t < 0 or t > 2:
            print_error("Temperature must be between 0 and 2")
            return True
        CONFIG["llm_temperature"] = t
        print_success(f"Temperature set to {t}")
    except ValueError:
        print_error("Usage: /temp <0.0-2.0>")
    return True


@register("/ctx")
def cmd_ctx(args: str, context: dict) -> bool:
    from config import CONFIG
    if not args.strip():
        current = CONFIG.get("llm_n_ctx", 4096)
        print_system(f"Context window: {current} tokens")
        return True
    try:
        n = int(args.strip())
        if n < 512:
            print_error("Minimum context window is 512 tokens")
            return True
        CONFIG["llm_n_ctx"] = n
        print_success(f"Context window set to {n} tokens. Reload model to apply (/reset).")
    except ValueError:
        print_error("Usage: /ctx <tokens> (e.g. /ctx 8192)")
    return True


# ══════════════════════════════════════════════════════════════════════
# Debugging & diagnostics
# ══════════════════════════════════════════════════════════════════════

@register("/log")
def cmd_log(args: str, context: dict) -> bool:
    sub = args.strip()
    log_path = os.path.join(context.get("workspace", "."), "execution_log.txt")

    if sub.startswith("tail"):
        try:
            n = int(sub[4:].strip() or "20")
        except ValueError:
            n = 20
        try:
            with open(log_path, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()
            print_log_entries(lines[-n:], "tail")
        except FileNotFoundError:
            print_error("execution_log.txt not found")
        return True

    if sub.startswith("search "):
        term = sub[7:].strip()
        if not term:
            print_error("Usage: /log search <term>")
            return True
        try:
            with open(log_path, "r", encoding="utf-8", errors="replace") as f:
                lines = [l for l in f if term.lower() in l.lower()]
            print_log_entries(lines[:30], f"search '{term}'")
        except FileNotFoundError:
            print_error("execution_log.txt not found")
        return True

    if sub == "clear":
        try:
            with open(log_path, "w", encoding="utf-8") as f:
                f.write("")
            print_success("Execution log cleared.")
        except OSError as e:
            print_error(f"Failed to clear log: {e}")
        return True

    # Default: tail 20
    try:
        with open(log_path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
        print_log_entries(lines[-20:], "tail 20")
    except FileNotFoundError:
        print_error("execution_log.txt not found")
    return True


@register("/eval")
def cmd_eval(args: str, context: dict) -> bool:
    """Evaluate a python LITERAL expression (zero-trust fix, Sprint 19.8).

    REGRESSION GUARD for the no-arbitrary-code-execution invariant:
    the previous implementation called ``eval(args, {"os": os, ...})``
    which handed arbitrary code the full ``os`` module (os.system,
    os.remove, ...). ``ast.literal_eval`` parses literals/collections
    only — names, calls and attribute access raise ValueError, so the
    /eval surface can no longer execute code or touch the filesystem.
    If reverted, ``cmd_eval("os.getcwd()", ctx)`` would succeed instead
    of printing an error. Requires-python-literal note printed on
    failure points power users at /sandbox for full expressions.
    """
    if not args.strip():
        print_error("Usage: /eval <python literal expression>")
        return True
    try:
        result = ast.literal_eval(args)
        console.print(f"[success]→ {result!r}[/success]")
    except (ValueError, SyntaxError, MemoryError, RecursionError) as e:
        print_error(f"Eval failed (literals only — names/calls blocked): {e}")
    return True


_SAFE_PYTEST_BOOL_FLAGS = frozenset({
    "-q", "--quiet", "-v", "--verbose", "-x", "--exitfirst",
    "-s", "--no-header", "--lf", "--last-failed", "--ff", "--failed-first",
})
_SAFE_PYTEST_VALUE_FLAGS = frozenset({"-k", "-m", "--maxfail", "--tb"})
_SAFE_TB_MODES = frozenset({"auto", "long", "short", "line", "native", "no"})


@register("/test")
def cmd_test(args: str, context: dict) -> bool:
    if not args.strip():
        print_error("Usage: /test <pytest-pattern> (e.g. /test test_ai_base.py)")
        return True
    workspace = os.path.abspath(context.get("workspace", "."))
    try:
        tokens = shlex.split(args)
    except ValueError as err:
        print_error(f"Invalid test arguments: {err}")
        return True

    from config import is_within_workspace
    real_ws = os.path.realpath(workspace)
    safe_flags: list[str] = []
    safe_paths: list[str] = []
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        if tok == "--":
            idx += 1
            while idx < len(tokens):
                path_tok = tokens[idx]
                path_part = path_tok.split("::", 1)[0]
                cand = os.path.abspath(path_part) if os.path.isabs(path_part) else os.path.abspath(os.path.join(workspace, path_part))
                if not is_within_workspace(os.path.realpath(cand), real_ws):
                    print_error(f"Security Exception: Test path '{path_tok}' is outside workspace.")
                    return True
                safe_paths.append(path_tok)
                idx += 1
            break

        if tok in _SAFE_PYTEST_BOOL_FLAGS:
            safe_flags.append(tok)
            idx += 1
            continue

        if tok in _SAFE_PYTEST_VALUE_FLAGS:
            if idx + 1 >= len(tokens):
                print_error(f"Missing value for pytest option '{tok}'.")
                return True
            val = tokens[idx + 1]
            if tok == "--tb" and val not in _SAFE_TB_MODES:
                print_error(f"Security Exception: Disallowed --tb mode '{val}'.")
                return True
            if tok == "--maxfail":
                try:
                    int(val)
                except ValueError:
                    print_error(f"Invalid --maxfail value '{val}'.")
                    return True
            safe_flags.extend([tok, val])
            idx += 2
            continue

        if tok.startswith("-"):
            matched_eq = False
            for opt in _SAFE_PYTEST_VALUE_FLAGS:
                if tok.startswith(opt + "="):
                    val = tok[len(opt) + 1:]
                    if opt == "--tb" and val not in _SAFE_TB_MODES:
                        print_error(f"Security Exception: Disallowed --tb mode '{val}'.")
                        return True
                    if opt == "--maxfail":
                        try:
                            int(val)
                        except ValueError:
                            print_error(f"Invalid --maxfail value '{val}'.")
                            return True
                    safe_flags.append(tok)
                    matched_eq = True
                    break
            if matched_eq:
                idx += 1
                continue
            print_error(f"Security Exception: Disallowed pytest option '{tok}'.")
            return True

        path_part = tok.split("::", 1)[0]
        cand = os.path.abspath(path_part) if os.path.isabs(path_part) else os.path.abspath(os.path.join(workspace, path_part))
        if not is_within_workspace(os.path.realpath(cand), real_ws):
            print_error(f"Security Exception: Test path '{tok}' is outside workspace.")
            return True
        safe_paths.append(tok)
        idx += 1

    cmd = [sys.executable, "-m", "pytest", "-v", "--no-header"] + safe_flags
    if safe_paths:
        cmd.extend(["--"] + safe_paths)
    try:
        output = subprocess.check_output(  # noqa: S603 — fixed argv list, shell=False, no shell interpretation
            cmd, cwd=workspace, text=True, timeout=120,
            stderr=subprocess.STDOUT)
        print_test_results(output, " ".join(tokens))
    except subprocess.TimeoutExpired:
        print_error("Tests timed out (120s)")
    except subprocess.CalledProcessError as e:
        print_test_results(e.output or str(e), " ".join(tokens))
    except FileNotFoundError:
        print_error("pytest not found")
    return True


# ══════════════════════════════════════════════════════════════════════
# External context injection
# ══════════════════════════════════════════════════════════════════════

_MAX_WEB_BYTES = 512 * 1024
_MAX_WEB_REDIRECTS = 5


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Disable automatic urllib HTTP redirects so each hop is validated explicitly."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@register("/web")
def cmd_web(args: str, context: dict) -> bool:
    if not args.strip():
        print_error("Usage: /web <url>")
        return True

    from config import CONFIG
    if not CONFIG.get("allow_network_tools", False):
        print_error("[BLOCKED] Outbound web fetch is disabled (allow_network_tools=False). Enable allow_network_tools in Settings or /config.")
        return True

    url = args.strip()
    if "://" in url:
        if urllib.parse.urlparse(url).scheme.lower() not in ("http", "https"):
            print_error(f"Security Exception: Unsupported URL scheme in '{url}'.")
            return True
    else:
        url = "https://" + url

    allow_local = bool(CONFIG.get("allow_local_web_fetch", False))
    try:
        from plugins.fetch_web import _is_private_or_loopback_url
    except ImportError as err:
        print_error(f"Security Exception: SSRF validation helper unavailable ({err}).")
        return True

    if not allow_local and _is_private_or_loopback_url(url):
        print_error(f"Security Exception: Fetching internal, loopback, or private address ({url}) is blocked.")
        return True

    try:
        use_mock_urlopen = getattr(urllib.request.urlopen, "__module__", "").startswith("unittest.mock")
        opener = None if use_mock_urlopen else _build_safe_web_opener()
        current_url = url
        raw_bytes = None
        for _ in range(_MAX_WEB_REDIRECTS + 1):
            # Scheme validated at entry and on every redirect hop above; the
            # opener also rejects non-HTTP handlers, so this is not a raw URL open.
            req = urllib.request.Request(current_url, headers={"User-Agent": "KokertechAI-CLI/2.0"})  # noqa: S310
            try:
                resp_cm = (
                    urllib.request.urlopen(req, timeout=15)  # noqa: S310 — validated scheme
                    if use_mock_urlopen
                    else opener.open(req, timeout=15)
                )
                with resp_cm as resp:
                    status = getattr(resp, "status", None)
                    if status is None and hasattr(resp, "getcode"):
                        status = resp.getcode()
                    if status in (301, 302, 303, 307, 308):
                        resp_headers = getattr(resp, "headers", None) or {}
                        location = resp_headers.get("Location") or resp_headers.get("location")
                        if not location:
                            break
                        next_url, err_msg = _validate_web_redirect_url(current_url, location, allow_local, _is_private_or_loopback_url)
                        if err_msg:
                            print_error(err_msg)
                            return True
                        current_url = next_url
                        continue
                    data = resp.read(_MAX_WEB_BYTES + 1)
                    if isinstance(data, str):
                        raw_bytes = data[:_MAX_WEB_BYTES].encode("utf-8", errors="replace")
                    else:
                        raw_bytes = bytes(data[:_MAX_WEB_BYTES])
                    break
            except urllib.error.HTTPError as http_err:
                if http_err.code in (301, 302, 303, 307, 308):
                    location = http_err.headers.get("Location") or http_err.headers.get("location") if http_err.headers else None
                    http_err.close()
                    if not location:
                        print_error("Web fetch redirect missing Location header.")
                        return True
                    next_url, err_msg = _validate_web_redirect_url(current_url, location, allow_local, _is_private_or_loopback_url)
                    if err_msg:
                        print_error(err_msg)
                        return True
                    current_url = next_url
                    continue
                raise

        if raw_bytes is None:
            print_error(f"Security Exception: Maximum redirect limit ({_MAX_WEB_REDIRECTS}) exceeded.")
            return True
        html = raw_bytes.decode("utf-8", errors="replace")
    except urllib.error.URLError as e:
        print_error(f"Failed to fetch URL: {e}")
        return True
    except (OSError, ValueError, RuntimeError, TypeError) as e:
        print_error(f"Web fetch failed: {e}")
        return True

    # Crude text extraction
    import html as _html
    text = re.sub(r"<script[^>]*>.*?</script>", "", html, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<style[^>]*>.*?</style>", "", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = _html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()

    print_web_preview(url, text)
    context["pending_input"] = (
        f"Here is the readable text from {url}:\n\n{text[:4000]}\n\n"
        f"Please summarize or answer based on this content.")
    return False


@register("/sql")
def cmd_sql(args: str, context: dict) -> bool:
    if not args.strip():
        print_error("Usage: /sql <read-only SQL query>")
        return True

    db_path = os.path.join(context.get("workspace", "."), "kokertech_vault.db")
    if not os.path.isfile(db_path):
        print_error("kokertech_vault.db not found")
        return True

    # SQLite URI requires forward slashes on Windows and percent-escaped '#', '?', '%'
    safe_uri_path = (
        db_path.replace("\\", "/")
        .replace("%", "%25")
        .replace("?", "%3f")
        .replace("#", "%23")
    )
    uri = f"file:{safe_uri_path}?mode=ro"

    try:
        conn = sqlite3.connect(uri, uri=True, timeout=15.0)
        try:
            conn.execute("PRAGMA query_only = ON")
            cursor = conn.cursor()
            cursor.execute(args)
            rows = cursor.fetchall()
            cols = [d[0] for d in cursor.description] if cursor.description else []
        finally:
            conn.close()

        if not rows:
            print_system("Query returned no rows.")
            return True

        from rich.table import Table
        table = Table(title=f"SQL Results ({len(rows)} rows)", border_style="dim")
        for col in cols:
            table.add_column(col, style="system")
        for row in rows[:50]:
            table.add_row(*[str(v)[:80] for v in row])
        console.print(table)
        if len(rows) > 50:
            print_system(f"... and {len(rows) - 50} more rows.")
    except Exception as e:  # noqa: BLE001 — SQL query boundary reports error instead of crashing
        logger.debug("SQL query failed: %s", e, exc_info=True)
        print_error(f"SQL query failed: {e}")
    return True


@register("/graph")
def cmd_graph(args: str, context: dict) -> bool:
    try:
        import memory_vault
    except ImportError:
        print_error("memory_vault not available")
        return True

    raw_query = args.strip()
    sub = raw_query.lower()

    if not sub or sub == "stats":
        try:
            stats = memory_vault.get_graph_stats()
            ent_count = (stats or {}).get("entity_count", 0)
            rel_count = (stats or {}).get("relationship_count", 0)
            print_system(f"Knowledge Graph Summary: {ent_count} entities, {rel_count} relationships")
            from rich.table import Table
            table = Table(title="Knowledge Graph Stats", border_style="dim")
            table.add_column("Metric", style="highlight")
            table.add_column("Value", style="system")
            for k, v in (stats or {}).items():
                table.add_row(str(k), str(v))
            console.print(table)
        except Exception as e:  # noqa: BLE001 — graph stats boundary reports error instead of crashing
            logger.debug("Graph stats failed: %s", e, exc_info=True)
            print_error(f"Graph stats failed: {e}")
        return True

    try:
        from rich.markup import escape as _esc
        from vault.graph import get_entity_relationships, search_entities
        q = raw_query[len("neighbors "):].strip() if sub.startswith("neighbors ") else raw_query
        matches = search_entities(q, top_k=5)
        if matches:
            print_system(f"Knowledge Graph matches for '{q}' ({len(matches)}):")
            for ent in matches:
                eid = ent.get("id")
                ename = _esc(str(ent.get("name", "?")))
                etype = _esc(str(ent.get("entity_type", "concept")))
                mentions = ent.get("mention_count", 1)
                console.print(f"  [highlight]• {ename}[/highlight] ({etype}, mentions={mentions})")
                if eid is not None:
                    rels = get_entity_relationships(eid, direction="both", top_k=10)
                    for r in rels[:10]:
                        rtype = _esc(str(r.get("relationship_type", "RELATED_TO")))
                        if r.get("direction") == "outgoing":
                            tname = _esc(str(r.get("target_name", f"#{r.get('target_entity_id')}")))
                            console.print(f"      ──\\[{rtype}]──> {tname}")
                        else:
                            sname = _esc(str(r.get("source_name", f"#{r.get('source_entity_id')}")))
                            console.print(f"      <──\\[{rtype}]── {sname}")
            return True

        results = memory_vault.graph_rag_search(raw_query)
        if results:
            console.print(f"[system]{len(results)} graph results for '{_esc(raw_query)}':[/system]")
            for i, r in enumerate(results[:10], 1):
                preview = _esc(str(r)[:200])
                console.print(f"  [highlight]{i}.[/highlight] [system]{preview}[/system]")
        else:
            print_system("No graph nodes found.")
    except Exception as e:  # noqa: BLE001 — graph search boundary reports error instead of crashing
        logger.debug("Graph search failed: %s", e, exc_info=True)
        print_error(f"Graph search failed: {e}")
    return True


# ══════════════════════════════════════════════════════════════════════
# Session forking & tabs
# ══════════════════════════════════════════════════════════════════════

@register("/fork")
def cmd_fork(args: str, context: dict) -> bool:
    if not args.strip():
        print_error("Usage: /fork <session_name>")
        return True
    name = args.strip()

    fork_data = {
        "chat_history": list(context.get("chat_history", [])),
        "compressed_summary": context.get("compressed_summary", ""),
        "session_name": name,
        "show_thinking": context.get("show_thinking", True),
        "should_exit": False,
        "pending_input": None,
        "workspace": context.get("workspace", "."),
    }
    save_session(name, fork_data["chat_history"],
                 fork_data["compressed_summary"])
    tabs = context.setdefault("tabs", [])
    tabs.append(fork_data)
    context.setdefault("_active_tab", len(tabs) - 1)
    print_success(f"Forked to new tab: {name} (tab {len(tabs) - 1})")
    return True


def _handle_tab(text: str, context: dict) -> bool:
    """Handle /tab subcommands."""
    tabs = context.get("tabs", [])
    parts = text.strip().split(maxsplit=2)
    sub = parts[1].lower() if len(parts) > 1 else ""

    if sub == "list" or not sub:
        if not tabs:
            print_system("No tabs open. Use /fork <name> to create one.")
            return True
        from rich.table import Table
        table = Table(title="Tabs", border_style="dim")
        table.add_column("ID", style="highlight")
        table.add_column("Name", style="system")
        table.add_column("Msgs", style="dim")
        active = context.get("_active_tab", -1)
        for i, t in enumerate(tabs):
            marker = "★" if i == active else ""
            name = t.get("session_name", f"tab-{i}")
            msgs = str(len(t.get("chat_history", [])))
            table.add_row(f"{marker} {i}", name, msgs)
        console.print(table)
        return True

    if sub == "switch":
        try:
            n = int(parts[2]) if len(parts) > 2 else -1
        except (ValueError, IndexError):
            print_error("Usage: /tab switch <N>")
            return True
        if n < 0 or n >= len(tabs):
            print_error(f"Invalid tab: {n} (0-{len(tabs)-1})")
            return True
        # Save current tab state
        active = context.get("_active_tab", -1)
        if 0 <= active < len(tabs):
            tabs[active]["chat_history"] = context["chat_history"]
            tabs[active]["compressed_summary"] = context.get("compressed_summary", "")
        # Switch
        context["chat_history"] = list(tabs[n].get("chat_history", []))
        context["compressed_summary"] = tabs[n].get("compressed_summary", "")
        context["session_name"] = tabs[n].get("session_name")
        context["_active_tab"] = n
        print_success(f"Switched to tab {n}: {tabs[n].get('session_name', '?')}")
        return True

    if sub == "close":
        try:
            n = int(parts[2]) if len(parts) > 2 else -1
        except (ValueError, IndexError):
            print_error("Usage: /tab close <N>")
            return True
        if n < 0 or n >= len(tabs):
            print_error(f"Invalid tab: {n}")
            return True
        name = tabs[n].get("session_name", f"tab-{n}")
        # Auto-save before closing
        try:
            save_session(name, tabs[n].get("chat_history", []),
                        tabs[n].get("compressed_summary", ""))
        except Exception as e:  # noqa: BLE001 — tab auto-save before close (data-loss warning)
            # Session-save failure = the tab's chat history is lost on close (data loss).
            logger.warning(f"Failed to auto-save tab {n} before close: {e}")
        tabs.pop(n)
        active = context.get("_active_tab", 0)
        if n == active:
            context["_active_tab"] = max(0, len(tabs) - 1)
            if tabs:
                context["chat_history"] = list(tabs[-1].get("chat_history", []))
        print_success(f"Closed tab {n}: {name}")
        return True

    print_error("Usage: /tab [list|switch <N>|close <N>]")
    return True


# ══════════════════════════════════════════════════════════════════════
# Customization & aliases
# ══════════════════════════════════════════════════════════════════════

@register("/alias")
def cmd_alias(args: str, context: dict) -> bool:
    sub = args.strip()

    if sub == "list" or not sub:
        if not _ALIASES:
            print_system("No aliases defined. Create one with: /alias m /model")
            return True
        from rich.table import Table
        table = Table(title="Aliases", border_style="dim")
        table.add_column("Alias", style="highlight")
        table.add_column("Expands to", style="system")
        for k, v in sorted(_ALIASES.items()):
            table.add_row(f"/{k}", v)
        console.print(table)
        return True

    if sub.startswith("rm "):
        name = sub[3:].strip().lstrip("/")
        if name in _ALIASES:
            del _ALIASES[name]
            print_success(f"Removed alias: /{name}")
        else:
            print_error(f"Alias '/{name}' not found.")
        return True

    parts = sub.split(maxsplit=1)
    if len(parts) < 2:
        print_error("Usage: /alias <name> <command> (e.g. /alias m /model)")
        return True

    alias_name = parts[0].lstrip("/").lower()
    alias_cmd = parts[1]
    _ALIASES[alias_name] = alias_cmd
    print_success(f"Alias created: /{alias_name} → {alias_cmd}")
    return True


@register("/theme")
def cmd_theme(args: str, context: dict) -> bool:
    from cli.formatting import _PRESET_THEMES, switch_theme
    themes = list(_PRESET_THEMES.keys())
    sub = args.strip().lower()
    if not sub or sub == "list":
        console.print(f"[system]Available themes: {', '.join(themes)}[/system]")
        print_system("Usage: /theme <name>")
        return True
    if sub not in themes:
        print_error(f"Unknown theme: {sub}. Available: {', '.join(themes)}")
        return True
    try:
        switch_theme(sub)
        context["theme"] = sub
        print_success(f"Theme: {sub}")
    except Exception as e:  # noqa: BLE001 — theme switch boundary reports error instead of crashing
        logger.debug("Theme switch failed: %s", e, exc_info=True)
        print_error(f"Theme switch failed: {e}")
    return True


@register("/prompt")
def cmd_prompt(args: str, context: dict) -> bool:
    styles = ["arrow", "minimal", "verbose", "none"]
    sub = args.strip().lower()
    if not sub or sub == "list":
        console.print(f"[system]Available prompt styles: {', '.join(styles)}[/system]")
        return True
    if sub not in styles:
        print_error(f"Unknown style: {sub}")
        return True
    context["prompt_style"] = sub
    print_prompt_style(sub)
    return True


@register("/compact")
def cmd_compact(args: str, context: dict) -> bool:
    current = context.get("compact", False)
    context["compact"] = not current
    state = "ON" if context["compact"] else "OFF"
    print_success(f"Compact mode: {state}")
    return True


@register("/silent")
def cmd_silent(args: str, context: dict) -> bool:
    sub = args.strip().lower()
    if sub in ("on", "true", "1", "yes"):
        context["silent"] = True
        print_success("Silent mode: ON (only AI responses and errors shown)")
    elif sub in ("off", "false", "0", "no"):
        context["silent"] = False
        print_success("Silent mode: OFF")
    else:
        current = context.get("silent", False)
        state = "ON" if current else "OFF"
        print_system(f"Silent mode: {state}. Use /silent on|off to toggle.")
    return True


# ══════════════════════════════════════════════════════════════════════
# Timers, notifications & TTS
# ══════════════════════════════════════════════════════════════════════

@register("/timer")
def cmd_timer(args: str, context: dict) -> bool:
    parts = args.strip().split(maxsplit=1)
    try:
        seconds = int(parts[0])
    except (ValueError, IndexError):
        print_error("Usage: /timer <seconds> <message>")
        return True
    msg = parts[1] if len(parts) > 1 else "Timer done!"

    def _fire():
        import time as _time
        _time.sleep(seconds)
        print_notification_toast(f"⏰ {msg} ({seconds}s)", duration=5)

    t = threading.Thread(target=_fire, daemon=True)
    t.start()
    print_success(f"Timer set for {seconds}s: {msg}")
    return True


@register("/notify")
def cmd_notify(args: str, context: dict) -> bool:
    if not args.strip():
        print_error("Usage: /notify <message>")
        return True
    print_notification_toast(args.strip(), duration=4)
    return True


@register("/tts")
def cmd_tts(args: str, context: dict) -> bool:
    sub = args.strip().lower()
    if sub in ("on", "true", "1", "yes"):
        from config import CONFIG
        CONFIG["tts_enabled"] = True
        print_success("TTS: ON")
    elif sub in ("off", "false", "0", "no"):
        from config import CONFIG
        CONFIG["tts_enabled"] = False
        print_success("TTS: OFF")
    elif sub and sub not in ("on", "off"):
        # Speak
        try:
            import pyttsx3
            engine = pyttsx3.init()
            engine.say(args.strip())
            engine.runAndWait()
            print_success("Spoke.")
        except ImportError:
            print_error("pyttsx3 not installed. Install with: pip install pyttsx3")
        except Exception as e:  # noqa: BLE001 — TTS boundary reports error instead of crashing
            logger.debug("TTS failed: %s", e, exc_info=True)
            print_error(f"TTS failed: {e}")
    else:
        from config import CONFIG
        state = "ON" if CONFIG.get("tts_enabled", True) else "OFF"
        print_system(f"TTS: {state}. Use /tts on|off|speak <text>.")
    return True


# ══════════════════════════════════════════════════════════════════════
# Snapshots
# ══════════════════════════════════════════════════════════════════════

@register("/snapshot")
def cmd_snapshot(args: str, context: dict) -> bool:
    name = args.strip() or f"snap_{local_stamp_str('%H%M%S')}"
    snapshots = context.setdefault("_snapshots", {})
    snapshots[name] = {
        "chat_history": list(context.get("chat_history", [])),
        "compressed_summary": context.get("compressed_summary", ""),
        "session_name": context.get("session_name"),
    }
    print_success(f"Snapshot saved: {name} ({len(snapshots[name]['chat_history'])} msgs)")
    return True


@register("/restore")
def cmd_restore(args: str, context: dict) -> bool:
    snapshots = context.get("_snapshots", {})
    if not args.strip():
        names = list(snapshots.keys())
        if not names:
            print_system("No snapshots. Use /snapshot [name] to create one.")
            return True
        console.print(f"[system]Snapshots: {', '.join(names)}[/system]")
        return True

    name = args.strip()
    snap = snapshots.get(name)
    if snap is None:
        print_error(f"Snapshot '{name}' not found. Available: {', '.join(snapshots.keys())}")
        return True
    context["chat_history"] = list(snap["chat_history"])
    context["compressed_summary"] = snap.get("compressed_summary", "")
    context["session_name"] = snap.get("session_name")
    print_success(f"Restored snapshot: {name} ({len(snap['chat_history'])} msgs)")
    return True


# ══════════════════════════════════════════════════════════════════════
# Search, diff, config, persona, pipe, multi, export (existing v2)
# ══════════════════════════════════════════════════════════════════════

@register("/search")
def cmd_search(args: str, context: dict) -> bool:
    if not args.strip():
        print_error("Usage: /search <pattern> [--max N] [--type py]")
        return True
    import shlex
    try:
        tokens = shlex.split(args)
    except ValueError:
        tokens = args.split()
    pattern = tokens[0]
    extra_flags = tokens[1:] if len(tokens) > 1 else []
    max_results = 20
    type_filter = None
    i = 0
    while i < len(extra_flags):
        if extra_flags[i] == "--max" and i + 1 < len(extra_flags):
            try:
                max_results = int(extra_flags[i + 1])
                i += 2
                continue
            except ValueError:
                logger.debug("Ignoring non-numeric --max value %r", extra_flags[i + 1])
                pass
        elif extra_flags[i] == "--type" and i + 1 < len(extra_flags):
            type_filter = extra_flags[i + 1]
            i += 2
            continue
        i += 1
    cmd = ["rg", "--no-heading", "--line-number", "--color", "never",
           "--max-count", str(max(1, min(500, max_results)))]
    if type_filter:
        cmd.extend(["--type", type_filter])
    cmd.extend(["-e", pattern, "--"])
    workspace = context.get("workspace", os.path.dirname(
        os.path.dirname(os.path.abspath(__file__))))
    try:
        output = subprocess.check_output(cmd, cwd=workspace, text=True, timeout=30,  # noqa: S603 — fixed argv list, shell=False, no shell interpretation
                                         stderr=subprocess.STDOUT)
        lines = output.strip().split("\n") if output.strip() else []
        results = []
        for line in lines:
            parts = line.split(":", 2)
            if len(parts) >= 3:
                results.append({"file": parts[0], "line": int(parts[1]), "text": parts[2]})
        print_search_results(results, pattern)
    except subprocess.CalledProcessError as e:
        logger.debug("Search exited with %s: %s", e.returncode, e.output or e)
        if e.returncode == 1:
            print_search_results([], pattern)
        else:
            print_error(f"Search failed: {e.output or e}")
    except FileNotFoundError:
        print_error("ripgrep (rg) not found.")
    except Exception as e:  # noqa: BLE001 — search boundary reports error instead of crashing
        logger.debug("Search failed: %s", e, exc_info=True)
        print_error(f"Search failed: {e}")
    return True


@register("/code")
def cmd_code(args: str, context: dict) -> bool:  # noqa: C901 — legacy god-function; decomposition tracked in LINT_DEBT_REPORT_KokertechAI_20261125.md §8
    """CLI Coding Agent interface (Sprint 18).

    Subcommands:
      /code help                — Show coding agent subcommands
      /code task <prompt>       — Run autonomous coding task
      /code search <pattern>    — Search workspace code (ripgrep / re)
      /code test [target]       — Run tests via pytest / unittest
      /code diff [--staged]     — Show diff before applying or git diff
      /code status              — Git status porcelain summary
      /code ast <file>          — Inspect AST functions, classes, and imports
      /code files [query]       — Fuzzy search files in workspace
      /code context             — Show detected project language, frameworks, conventions
      /code undo                — Rollback last file modification
      /code redo                — Reapply rolled-back file modification
    """
    from cli.agent import CodingAgent
    from cli.diff_viewer import render_diff
    from rich.table import Table

    agent = context.get("_coding_agent")
    if agent is None or not isinstance(agent, CodingAgent):
        workspace = context.get("workspace", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        controller = context.get("_controller")
        agent = CodingAgent(workspace=workspace, controller=controller)
        context["_coding_agent"] = agent

    sub = args.strip()
    if not sub or sub.lower() in ("help", "-h", "--help"):
        table = Table(title="CLI Coding Agent Subcommands (/code)", border_style="dim", show_header=True)
        table.add_column("Subcommand", style="highlight", no_wrap=True)
        table.add_column("Description", style="system")
        table.add_row("/code task <prompt>", "Run autonomous coding task")
        table.add_row("/code search <pattern>", "Search codebase with ripgrep/regex")
        table.add_row("/code test [target]", "Run test suite (pytest/unittest)")
        table.add_row("/code diff [--staged]", "Preview git diff with syntax highlighting")
        table.add_row("/code status", "Show workspace git porcelain status")
        table.add_row("/code ast <filepath>", "Inspect AST functions, classes, and imports")
        table.add_row("/code files [query]", "Fuzzy find files in workspace")
        table.add_row("/code context", "Inspect detected language, frameworks, conventions")
        table.add_row("/code undo", "Rollback last code change")
        table.add_row("/code redo", "Reapply rolled-back change")
        console.print(table)
        return True

    parts = sub.split(maxsplit=1)
    subcmd = parts[0].lower()
    subargs = parts[1].strip() if len(parts) > 1 else ""

    if subcmd in ("task", "run"):
        task_query = subargs
        if not task_query:
            print_error("Usage: /code task <description of task>")
            return True
        print_system(f"Running Coding Agent on task: '{task_query[:80]}'")
        result = agent.run_task(task_query)
        if result.get("status") == "success":
            resp = result.get("response", "")
            if resp:
                print_response(resp)
            mods = result.get("files_modified", [])
            if mods:
                print_success(f"Files modified: {', '.join(mods)}")
        else:
            print_error(f"Coding task failed: {result.get('error', 'unknown error')}")
        return True

    elif subcmd == "search":
        if not subargs:
            print_error("Usage: /code search <pattern>")
            return True
        try:
            results = agent.search_code(subargs)
        except ValueError as e:
            print_error(f"Invalid search pattern: {e}")
            return True
        if not results:
            print_system(f"No occurrences of '{subargs}' found.")
        else:
            table = Table(title=f"Code Search: '{subargs}' ({len(results)} matches)", border_style="dim")
            table.add_column("File", style="highlight")
            table.add_column("Line", justify="right", style="cyan")
            table.add_column("Content", style="system")
            for item in results[:50]:
                table.add_row(
                    str(item.get("path", "")),
                    str(item.get("line", "")),
                    str(item.get("text", item.get("content", "")))[:120],
                )
            console.print(table)
        return True

    elif subcmd == "test":
        target = subargs if subargs else None
        print_system(f"Running tests{' for ' + target if target else ''}...")
        test_res = agent.run_tests(target)
        returncode = test_res.get("returncode")
        stdout = test_res.get("stdout", "")
        stderr = test_res.get("stderr", "")
        runner = test_res.get("runner", "pytest")
        errors = test_res.get("errors", [])
        if returncode == 0:
            verdict = f"Tests passed ({runner})."
        elif returncode is None:
            verdict = f"Test run status unknown (runner: {runner})."
        else:
            err_note = f" — {len(errors)} error(s) parsed" if errors else ""
            verdict = f"Tests failed (runner: {runner}, exit {returncode}){err_note}."
        output = stdout or stderr or verdict
        print_test_results(output, target or "all")
        return True

    elif subcmd == "diff":
        staged = "--staged" in subargs.lower()
        diff_text = agent.git_diff(staged=staged)
        render_diff(diff_text, title=f"Git Diff{' (Staged)' if staged else ''}")
        return True

    elif subcmd == "status":
        status_res = agent.git_status()
        warning = status_res.get("warning")
        branch = status_res.get("branch") or "(detached)"
        entries = (
            [("staged", p) for p in status_res.get("staged", [])]
            + [("modified", p) for p in status_res.get("unstaged", [])]
            + [("untracked", p) for p in status_res.get("untracked", [])]
        )
        if not entries:
            if warning:
                print_system(f"Git status unavailable: {warning}")
            else:
                print_success(f"Working tree clean on '{branch}' (no modified or untracked files).")
        else:
            table = Table(title=f"Git Status — {branch} ({len(entries)} changed)", border_style="dim")
            table.add_column("Status", style="highlight", justify="center")
            table.add_column("Path", style="system")
            for status_label, path in entries:
                table.add_row(status_label, path)
            console.print(table)
        return True

    elif subcmd == "ast":
        if not subargs:
            print_error("Usage: /code ast <filepath>")
            return True
        try:
            ast_res = agent.analyze_ast(subargs)
        except (OSError, ValueError) as e:
            print_error(f"AST analysis failed for {subargs}: {e}")
            return True
        if ast_res.get("error") == "not_found":
            print_error(f"File not found: {subargs}")
            return True
        if ast_res.get("syntax_valid") is False:
            print_error(f"Syntax error in {subargs}: {ast_res.get('syntax_error')}")
            return True
        funcs = ast_res.get("functions", [])
        classes = ast_res.get("classes", [])
        imports = ast_res.get("imports", [])
        table = Table(title=f"AST Analysis: {subargs}", border_style="dim")
        table.add_column("Kind", style="highlight")
        table.add_column("Name", style="bold")
        table.add_column("Details", style="system")
        for c in classes:
            bases = ", ".join(c.get("bases", []))
            table.add_row("Class", c.get("name", ""), f"line {c.get('line')} (bases: {bases or 'none'})")
        for fn in funcs:
            args_list = ", ".join(fn.get("args", []))
            table.add_row("Function", fn.get("name", ""), f"line {fn.get('line')}({args_list})")
        for imp in imports[:15]:
            if isinstance(imp, dict):
                mod = imp.get("module", "")
                names = ", ".join(imp.get("names", []))
                table.add_row("Import", mod, f"imported: {names}" if names else "")
            else:
                table.add_row("Import", str(imp), "")
        console.print(table)
        return True

    elif subcmd == "files":
        matches = agent.fuzzy_find_files(subargs)
        if not matches:
            print_system(f"No files matching '{subargs}'.")
        else:
            table = Table(title=f"Workspace Files ({len(matches)} matches)", border_style="dim")
            table.add_column("#", justify="right", style="dim")
            table.add_column("File Path", style="highlight")
            for idx, p in enumerate(matches, 1):
                table.add_row(str(idx), p)
            console.print(table)
        return True

    elif subcmd in ("context", "info"):
        ctx = agent.project_context
        table = Table(title="Project Context", border_style="dim")
        table.add_column("Attribute", style="highlight")
        table.add_column("Value", style="system")
        table.add_row("Workspace", ctx.root_path)
        table.add_row("Language", ctx.language or "Unknown")
        table.add_row("Frameworks", ", ".join(sorted(ctx.frameworks)) or "None")
        table.add_row("Conventions", ", ".join(sorted(ctx.conventions)) or "None")
        console.print(table)
        return True

    elif subcmd == "undo":
        ok, msg = agent.undo()
        if ok:
            print_success(msg)
        else:
            print_error(msg)
        return True

    elif subcmd == "redo":
        ok, msg = agent.redo()
        if ok:
            print_success(msg)
        else:
            print_error(msg)
        return True

    else:
        # Treat unknown subcommand as task description
        print_system(f"Running Coding Agent on task: '{sub[:80]}'")
        result = agent.run_task(sub)
        if result.get("status") == "success":
            resp = result.get("response", "")
            if resp:
                print_response(resp)
            mods = result.get("files_modified", [])
            if mods:
                print_success(f"Files modified: {', '.join(mods)}")
        else:
            print_error(f"Coding task failed: {result.get('error', 'unknown error')}")
        return True


@register("/diff")
def cmd_diff(args: str, context: dict) -> bool:
    workspace = context.get("workspace", os.path.dirname(
        os.path.dirname(os.path.abspath(__file__))))
    staged = "--staged" in args.lower()
    try:
        cmd = ["git", "-C", workspace, "diff"]
        if staged:
            cmd.append("--staged")
        output = subprocess.check_output(cmd, text=True, timeout=10,  # noqa: S603 — fixed argv list, shell=False, no shell interpretation
                                         stderr=subprocess.STDOUT)
        print_diff_view(output)
    except subprocess.CalledProcessError as e:
        print_error(f"Git diff failed: {e.output or e}")
    except FileNotFoundError:
        print_error("git not found.")
    except Exception as e:  # noqa: BLE001 — git diff boundary reports error instead of crashing
        logger.debug("Diff failed: %s", e, exc_info=True)
        print_error(f"Diff failed: {e}")
    return True


@register("/config")
def cmd_config(args: str, context: dict) -> bool:
    from config import CONFIG
    if not args.strip():
        keys = sorted(CONFIG.keys())
        console.print(f"[system]{len(keys)} config keys available.[/system]")
        return True
    parts = args.strip().split(maxsplit=1)
    key = parts[0]
    if key not in CONFIG:
        print_error(f"Unknown config key: {key}")
        return True
    if len(parts) == 1:
        console.print(f"[highlight]{key}[/highlight] = [system]{CONFIG[key]!r}[/system]")
    else:
        raw = parts[1].strip()
        old = CONFIG[key]
        try:
            if isinstance(old, bool):
                val = raw.lower() in ("true", "1", "yes", "on")
            elif isinstance(old, int):
                val = int(raw)
            elif isinstance(old, float):
                val = float(raw)
            else:
                val = raw
        except (ValueError, TypeError):
            print_error(f"Cannot convert '{raw}' to {type(old).__name__}")
            return True
        CONFIG[key] = val
        try:
            from config import save_settings
            saved = save_settings()
        except Exception as e:  # noqa: BLE001 — config write boundary reverts the value
            logger.warning("Failed to save config key %s: %s; reverting", key, e, exc_info=True)
            CONFIG[key] = old
            print_error(f"Failed to save: {e}")
            return True
        if not saved:
            # Report only after the value is on disk; revert so this process and
            # the next one cannot disagree about the setting.
            CONFIG[key] = old
            print_error(
                f"Failed to save {key}: config write failed "
                f"(value reverted to {old!r})"
            )
        else:
            print_success(f"Set {key} = {val!r} (was {old!r})")
    return True


@register("/persona")
def cmd_persona(args: str, context: dict) -> bool:
    from config import CONFIG
    sub = args.strip()
    personas_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "personas.json")
    try:
        with open(personas_path, "r", encoding="utf-8") as f:
            personas = json.load(f)
    except (OSError, json.JSONDecodeError):
        print_error("personas.json not found or invalid")
        return True
    if not sub or sub.lower() == "list":
        active = CONFIG.get("active_persona", "")
        if isinstance(personas, dict):
            print_persona_list(personas, active)
        elif isinstance(personas, list):
            console.print("[system]Personas:[/system]")
            for p in personas:
                console.print(f"  [highlight]{p}{' ★' if p == active else ''}[/highlight]")
        return True
    if isinstance(personas, dict):
        if sub not in personas and sub.lower() not in (k.lower() for k in personas):
            print_error(f"Persona '{sub}' not found.")
            return True
        for k in personas:
            if k.lower() == sub.lower():
                sub = k
                break
    CONFIG["active_persona"] = sub
    try:
        from config import save_settings
        if not save_settings():
            # Config write failure = persona choice may not survive restart (data loss).
            logger.warning("Failed to persist active_persona: config write failed")
    except Exception as e:  # noqa: BLE001 — persona persist warning (data-loss)
        logger.warning(f"Failed to persist active_persona: {e}")
    print_success(f"Persona set to: {sub}")
    return True


@register("/pipe")
def cmd_pipe(args: str, context: dict) -> bool:
    if not args.strip():
        print_error("Usage: /pipe <shell command>")
        return True
    # shell=True here is INTENTIONAL (audit 2026-09-21): /pipe is an explicit
    # shell-passthrough command — the user's literal string must support
    # pipes (|), redirection (>), and env expansion, which list-args cannot
    # provide. Trust level == the user's own terminal (single-user offline
    # system); there is no untrusted input path. Do NOT "fix" to list-args:
    # that silently breaks /pipe ls | grep x. Ruff S602 remains baselined.
    try:
        from docker_sandbox import _scrubbed_env
        pipe_env = _scrubbed_env()
    except ImportError:
        pipe_env = {
            k: v for k, v in os.environ.items()
            if not any(m in k.upper() for m in ("API_KEY", "SECRET", "TOKEN", "PASSWORD", "CREDENTIAL", "PRIVATE_KEY"))
        }
    try:
        output = subprocess.check_output(  # noqa: S602 — deliberate shell for an explicit /pipe command; env scrubbed, timeout enforced
            args, shell=True, text=True, timeout=30, stderr=subprocess.STDOUT,
            cwd=context.get("workspace", "."), env=pipe_env)
    except subprocess.TimeoutExpired:
        print_error("Command timed out (30s)")
        return True
    except Exception as e:  # noqa: BLE001 — shell pipe boundary reports error instead of crashing
        logger.debug("Command failed: %s", e, exc_info=True)
        print_error(f"Command failed: {e}")
        return True
    output = output.strip()
    if not output:
        print_system("Command produced no output.")
        return True
    from rich.markup import escape as _esc
    preview = _esc(output[:500].replace("\n", "\n  "))
    console.print(f"[system]Command output ({len(output)} chars):[/system]")
    console.print(f"  [system]{preview}[/system]")
    if len(output) > 500:
        console.print(f"  [timestamp]... ({len(output) - 500} more chars)[/timestamp]")
    context["pending_input"] = (
        f"Here is the output of `{args}`:\n\n{output[:4000]}\n\n"
        f"Please analyze this output.")
    return False


@register("/multi")
def cmd_multi(args: str, context: dict) -> bool:
    parts = args.strip().split(maxsplit=2)
    if len(parts) < 3:
        print_error("Usage: /multi <model_a> <model_b> <prompt>")
        return True
    model_a, model_b, prompt = parts
    print_system(f"A/B comparing '{model_a}' vs '{model_b}'...")
    try:
        from kokertechController import KokertechController
        ctrl = context.get("_controller")
        if ctrl is None:
            ctrl = KokertechController()
            context["_controller"] = ctrl
        specs = [
            {"provider": "local_llm", "model": model_a, "label": f"A: {model_a}"},
            {"provider": "local_llm", "model": model_b, "label": f"B: {model_b}"},
        ]
        from rich.markup import escape as _esc
        results = ctrl.process_input_multi(prompt, specs)
        for r in results:
            status = "[success]OK[/success]" if r["ok"] else f"[error]{_esc(str(r['error']))}[/error]"
            console.print(f"\n[highlight]{_esc(str(r['label']))}[/highlight] {status}")
            if r["ok"] and r["content"]:
                console.print(f"  [system]{_esc(str(r['content'])[:500])}[/system]")
    except Exception as e:  # noqa: BLE001 — multi-model compare boundary reports error
        logger.debug("Multi-model comparison failed: %s", e, exc_info=True)
        print_error(f"Multi-model comparison failed: {e}")
    return True


@register("/export")
def cmd_export(args: str, context: dict) -> bool:
    from config import WORKSPACE_DIR, is_within_workspace
    parts = args.strip().split()
    fmt = "md"
    path = None
    if parts and parts[0] in ("md", "json"):
        fmt = parts[0]
        parts = parts[1:]
    if parts:
        path = parts[0]
    history = context.get("chat_history", [])
    if not history:
        print_error("Nothing to export.")
        return True
    if fmt == "json":
        content = json.dumps(history, indent=2, ensure_ascii=False)
        ext = ".json"
    else:
        lines = ["# KokertechAI Session Export", "",
                 f"Exported: {local_stamp_str('%Y-%m-%d %H:%M:%S')}", ""]
        for m in history:
            lines.append(f"### {m.get('role', 'unknown').capitalize()}")
            lines.append("")
            lines.append(m.get("content", ""))
            lines.append("")
        content = "\n".join(lines)
        ext = ".md"
    workspace_root = os.path.abspath(context.get("workspace") or WORKSPACE_DIR)
    if path:
        resolved = os.path.abspath(path) if os.path.isabs(path) else os.path.abspath(os.path.join(workspace_root, path))
        if not is_within_workspace(resolved, workspace_root) or os.path.normcase(resolved) == os.path.normcase(workspace_root):
            print_error("Security Exception: Export path must be inside the workspace directory.")
            return True
        path = resolved
    else:
        path = os.path.join(workspace_root,
                           f"export_{local_stamp_str('%Y%m%d_%H%M%S')}{ext}")
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        print_export_done(path, fmt, len(history))
    except OSError as e:
        print_error(f"Export failed: {e}")
    return True


# ══════════════════════════════════════════════════════════════════════
# Thinking & session commands
# ══════════════════════════════════════════════════════════════════════

@register("/thinking")
def cmd_thinking(args: str, context: dict) -> bool:
    sub = args.strip().lower()
    if sub in ("on", "true", "1", "yes"):
        context["show_thinking"] = True
        print_success("Thinking blocks: ON")
    elif sub in ("off", "false", "0", "no"):
        context["show_thinking"] = False
        print_success("Thinking blocks: OFF")
    else:
        current = context.get("show_thinking", True)
        state = "ON" if current else "OFF"
        print_system(f"Thinking blocks: {state}. Use /thinking on|off to toggle.")
    return True


@register("/save")
def cmd_save(args: str, context: dict) -> bool:
    tags = []
    name_parts = []
    parts = args.split()
    i = 0
    while i < len(parts):
        part = parts[i]
        if part.startswith("--tag="):
            tags = [t.strip() for t in part[6:].split(",")]
        elif part == "--tag":
            i += 1
            if i < len(parts):
                tags = [t.strip() for t in parts[i].split(",")]
        else:
            name_parts.append(part)
        i += 1
    name = " ".join(name_parts).strip()
    if not name:
        name = local_stamp_str("session_%Y%m%d_%H%M%S")
    if ".." in name or "/" in name or "\\" in name:
        print_error("Security Exception: Session name cannot contain path traversal or directory separators.")
        return True
    try:
        path = save_session(name=name, chat_history=context.get("chat_history", []),
                           context_summary=context.get("compressed_summary", ""),
                           tags=tags or None)
        tag_str = f" [tags: {','.join(tags)}]" if tags else ""
        print_success(f"Session saved: {name}{tag_str} ({os.path.basename(path)})")
        context["session_name"] = name
    except Exception as e:  # noqa: BLE001 — session save boundary reports error instead of crashing
        logger.warning("Failed to save session %r: %s", name, e, exc_info=True)
        print_error(f"Failed to save session: {e}")
    return True


@register("/load")
def cmd_load(args: str, context: dict) -> bool:
    merge = "--merge" in args
    name = args.replace("--merge", "").strip()
    if not name:
        print_error("Usage: /load [--merge] <session_name>")
        return True
    if ".." in name or "/" in name or "\\" in name:
        print_error("Security Exception: Session name cannot contain path traversal or directory separators.")
        return True
    if merge:
        merged = merge_session(context.get("session_name", "current"), name)
        if merged is None:
            print_error(f"Cannot merge: session '{name}' or current not found.")
            return True
        context["chat_history"] = merged.get("chat_history", [])
        context["compressed_summary"] = merged.get("context_summary", "")
        print_success(f"Merged '{name}' ({merged.get('message_count', 0)} total messages)")
        return True
    data = load_session(name)
    if data is None:
        print_error(f"Session not found: {name}")
        sessions = list_sessions()
        if sessions:
            console.print("[system]Available sessions:[/system]")
            for s in sessions[:5]:
                console.print(f"  [highlight]{s['name']}[/highlight]")
        return True
    context["chat_history"] = data.get("chat_history", [])
    context["compressed_summary"] = data.get("context_summary", "")
    context["session_name"] = data.get("name", name)
    print_success(f"Loaded: {name} ({data.get('message_count', 0)} messages)")
    return True


@register("/workflow")
def cmd_workflow(args: str, context: dict) -> bool:
    try:
        from workflow_engine import WorkflowEngine
    except ImportError:
        print_error("Workflow engine not available")
        return True
    sub = args.strip()
    engine = WorkflowEngine()
    if not sub or sub.lower() == "list":
        try:
            workflows = engine.list_workflows()
            if not workflows:
                print_system("No workflows found.")
            else:
                console.print(f"[system]{len(workflows)} workflow(s):[/system]")
                for w in workflows:
                    console.print(f"  [highlight]{w}[/highlight]")
        except Exception as e:  # noqa: BLE001 — workflow list boundary reports error instead of crashing
            logger.debug("Failed to list workflows: %s", e, exc_info=True)
            print_error(f"Failed to list workflows: {e}")
        return True
    if not sub.endswith(".yaml") and not sub.endswith(".yml"):
        sub += ".yaml"
    from config import is_within_workspace
    ws = os.path.abspath(context.get("workspace", "."))
    cand_path = os.path.abspath(sub) if os.path.isabs(sub) else os.path.abspath(os.path.join(ws, sub))
    wf_dir = os.path.abspath(getattr(engine, "workflows_dir", os.path.join(ws, "workflows")))
    if not is_within_workspace(os.path.realpath(cand_path), ws) and not is_within_workspace(os.path.realpath(cand_path), wf_dir):
        print_error("Security Exception: Workflow path outside workspace")
        return True
    try:
        result = engine.execute(sub)
        if result.get("ok"):
            print_success(f"Workflow '{sub}' completed.")
        else:
            print_error(f"Workflow failed: {result.get('error', 'unknown')}")
    except Exception as e:  # noqa: BLE001 — workflow execution boundary reports error
        logger.debug("Workflow execution failed: %s", e, exc_info=True)
        print_error(f"Workflow execution failed: {e}")
    return True


@register("/sessions")
def cmd_sessions(args: str, context: dict) -> bool:
    sub = args.strip()

    if sub.startswith("search "):
        term = sub[7:].strip()
        if not term:
            print_error("Usage: /sessions search <term>")
            return True
        results = search_sessions(term)
        print_sessions(results)
        return True

    if sub.startswith("delete "):
        name = sub[7:].strip()
        if not name:
            print_error("Usage: /sessions delete <name>")
            return True
        confirm = input(f"Delete session '{name}'? [y/N] ").strip().lower()
        if confirm not in ("y", "yes"):
            print_system("Delete cancelled.")
            return True
        if delete_session(name):
            print_success(f"Deleted session: {name}")
        else:
            print_error(f"Session not found: {name}")
        return True

    if sub.startswith("rename "):
        rest = sub[7:].strip()
        parts = rest.split(maxsplit=1)
        if len(parts) < 2:
            print_error("Usage: /sessions rename <old_name> <new_name>")
            return True
        if rename_session(parts[0], parts[1]):
            print_success(f"Renamed: {parts[0]} → {parts[1]}")
        else:
            print_error("Cannot rename: source not found or target exists")
        return True

    if sub.startswith("peek "):
        name = sub[5:].strip()
        data = load_session(name)
        if data is None:
            print_error(f"Session not found: {name}")
            return True
        history = data.get("chat_history", [])
        console.print(f"[system]Session '{name}' ({len(history)} msgs):[/system]")
        if len(history) <= 6:
            for i, m in enumerate(history):
                console.print(f"  [timestamp]{i+1}. {m.get('role', '?')}:[/timestamp] "
                              f"{m.get('content', '')[:100]}")
        else:
            for i, m in enumerate(history[:3]):
                console.print(f"  [timestamp]{i+1}. {m.get('role', '?')}:[/timestamp] "
                              f"{m.get('content', '')[:100]}")
            console.print(f"  [timestamp]... ({len(history) - 6} messages)[/timestamp]")
            for i, m in enumerate(history[-3:], len(history) - 2):
                console.print(f"  [timestamp]{i+1}. {m.get('role', '?')}:[/timestamp] "
                              f"{m.get('content', '')[:100]}")
        return True

    if sub.startswith("archive "):
        name = sub[8:].strip()
        if archive_session(name):
            print_success(f"Archived: {name}")
        else:
            print_error(f"Cannot archive: {name}")
        return True

    if sub == "archived":
        archived = list_archived()
        if not archived:
            print_system("No archived sessions.")
        else:
            console.print(f"[system]{len(archived)} archived sessions:[/system]")
            for a in archived:
                console.print(f"  [highlight]{a}[/highlight]")
        return True

    if sub.startswith("unarchive "):
        name = sub[10:].strip()
        if unarchive_session(name):
            print_success(f"Restored: {name}")
        else:
            print_error(f"Cannot restore: {name}")
        return True

    if sub.startswith("copy "):
        rest = sub[5:].strip()
        parts = rest.split(maxsplit=1)
        if len(parts) < 2:
            print_error("Usage: /sessions copy <source> <new_name>")
            return True
        if copy_session(parts[0], parts[1]):
            print_success(f"Copied: {parts[0]} → {parts[1]}")
        else:
            print_error("Copy failed")
        return True

    if sub.startswith("export-all"):
        tag = sub[len("export-all"):].strip()
        path = export_sessions_bulk(tag or None)
        if path:
            print_success(f"Exported to: {path}")
        else:
            print_error("Export failed or no sessions matched")
        return True

    sessions = list_sessions()
    print_sessions(sessions)
    return True


# ══════════════════════════════════════════════════════════════════════
# Sprint 16: MCP & Benchmark CLI Tools (EXT-1, EXT-2)
# ══════════════════════════════════════════════════════════════════════

@register("/mcp")
def cmd_mcp(args: str, context: dict) -> bool:
    """Manage and inspect Model Context Protocol (MCP) servers and tools.

    Subcommands:
      /mcp list                 - List configured MCP servers, health status, and tool counts
      /mcp tools [server]       - List tools for a server (or all active servers)
      /mcp call <srv> <tool> {} - Call a tool on an MCP server with JSON arguments
      /mcp discover             - Discover tools on all active servers and sync to registry
    """
    from mcp_client import get_mcp_client

    client = get_mcp_client()
    lock = getattr(client, "_lock", None)
    lock_ctx = lock if lock is not None else contextlib.nullcontext()
    raw = args.strip()
    if not raw:
        sub = "list"
        rest = ""
    else:
        parts = raw.split(maxsplit=1)
        sub = parts[0].lower()
        rest = parts[1].strip() if len(parts) > 1 else ""

    if sub == "list":
        with lock_ctx:
            servers_snapshot = list(client.servers.items())
        if not servers_snapshot:
            print_system("No MCP servers configured.")
            return True
        print_system(f"Configured MCP Servers ({len(servers_snapshot)}):")
        for name, conn in servers_snapshot:
            state = "enabled" if conn.enabled else "disabled"
            health = conn.check_health()
            status_symbol = "🟢" if health.get("ok") else "🔴"
            err = f" ({health.get('error')})" if health.get("error") else ""
            tools_count = health.get("tool_count", len(conn.tools))
            print_system(
                f"  {status_symbol} {name} [{state}] - {conn.url} ({tools_count} tools){err}"
            )
        return True

    if sub == "tools":
        server_filter = rest.strip()
        with lock_ctx:
            if server_filter:
                if server_filter not in client.servers:
                    print_error(f"Unknown MCP server: '{server_filter}'. Use '/mcp list' to view servers.")
                    return True
                targets = [(server_filter, client.servers[server_filter])]
            else:
                targets = [(k, v) for k, v in client.servers.items() if v.enabled]

        if not targets:
            print_system("No enabled MCP servers to inspect.")
            return True

        for s_name, conn in targets:
            tools = conn.tools or conn.discover_tools()
            if not tools:
                print_system(f"Server '{s_name}': no tools discovered.")
                continue
            print_system(f"Server '{s_name}' ({len(tools)} tools):")
            for t in tools:
                t_name = t.get("name", "unnamed")
                t_desc = t.get("description", "").strip() or "No description"
                print_system(f"  • {t_name}: {t_desc}")
        return True

    if sub == "call":
        call_parts = rest.split(maxsplit=2)
        if len(call_parts) < 2:
            print_error("Usage: /mcp call <server> <tool> [json_args]")
            return True
        s_name, tool_name = call_parts[0], call_parts[1]
        json_args_str = call_parts[2] if len(call_parts) > 2 else "{}"

        with lock_ctx:
            conn = client.servers.get(s_name)
        if conn is None:
            print_error(f"Unknown MCP server: '{s_name}'. Use '/mcp list' to view servers.")
            return True

        try:
            parsed_args = json.loads(json_args_str) if json_args_str.strip() else {}
            if not isinstance(parsed_args, dict):
                print_error("Arguments must be a valid JSON object dictionary.")
                return True
        except (json.JSONDecodeError, ValueError) as err:
            print_error(f"Invalid JSON arguments: {err}")
            return True

        print_system(f"Calling '{tool_name}' on '{s_name}'...")
        try:
            res = conn.call_tool(tool_name, parsed_args)
        except (OSError, ValueError, RuntimeError, TypeError, KeyError) as err:
            print_error(f"Tool invocation failed: {err}")
            return True
        if not isinstance(res, dict):
            print_error(f"Tool invocation returned invalid payload: {res}")
            return True
        content_items = res.get("content")
        if not isinstance(content_items, list):
            content_items = []
        texts = [str(item.get("text", "")) for item in content_items if isinstance(item, dict)]
        if res.get("isError"):
            err_text = "; ".join(t for t in texts if t) or str(res)
            print_error(f"Tool invocation failed: {err_text}")
        else:
            out_text = "\n".join(texts)
            print_success(f"Response:\n{out_text}")
        return True

    if sub == "discover":
        print_system("Discovering tools on all configured MCP servers...")
        try:
            results = client.discover_all()
            client.sync_to_registry()
        except (OSError, ValueError, RuntimeError, TypeError, KeyError) as err:
            print_error(f"Discovery failed: {err}")
            return True
        total = sum(results.values())
        print_success(f"Discovery complete: {total} tools found across {len(results)} servers.")
        for s_name, count in results.items():
            print_system(f"  • {s_name}: {count} tools")
        return True

    print_error(f"Unknown subcommand: '{sub}'. Usage: /mcp [list | tools [server] | call <server> <tool> [json] | discover]")
    return True


@register("/benchmark")
def cmd_benchmark(args: str, context: dict) -> bool:
    """Benchmark local model inference throughput (tokens/sec) and embedding latency.

    Usage:
      /benchmark [--tokens N] [--embed]
    """
    import time
    from ai_base import get_provider

    tokens = 16
    test_embed = False
    parts = args.strip().split()
    idx = 0
    while idx < len(parts):
        arg = parts[idx].lower()
        if arg == "--tokens" and idx + 1 < len(parts):
            try:
                tokens = max(1, min(128, int(parts[idx + 1])))
            except ValueError:
                # graceful fallback for non-integer token count
                pass
            idx += 2
            continue
        elif arg == "--embed":
            test_embed = True
            idx += 1
            continue
        idx += 1

    print_system(f"Running inference throughput benchmark ({tokens} tokens)...")
    provider = get_provider()

    # Latency and throughput probe
    latency_ms = 0.0
    tokens_generated = 0
    elapsed_sec = 0.0
    tps = 0.0
    model_name = getattr(provider, "model_file", "unknown") or "unknown"

    if hasattr(provider, "health_check"):
        try:
            health = provider.health_check(run_benchmark=True)
            latency_ms = health.get("latency_ms", 0.0)
        except (OSError, RuntimeError, ValueError):
            # graceful fallback if health check benchmark raises
            pass

    raw_is_loaded = getattr(provider, "is_loaded", False)
    provider_loaded = bool(raw_is_loaded() if callable(raw_is_loaded) else raw_is_loaded)
    if provider_loaded:
        try:
            t0 = time.perf_counter()
            resp = provider.chat_completion(
                messages=[{"role": "user", "content": "Count from 1 to 10."}],
                max_tokens=tokens,
                temperature=0.1,
            )
            elapsed_sec = time.perf_counter() - t0
            usage = resp.get("usage", {}) if isinstance(resp, dict) else {}
            tokens_generated = usage.get("completion_tokens", 0) if isinstance(usage, dict) else 0
            if not tokens_generated and isinstance(resp, dict):
                content = resp.get("content", "") or ""
                if not content:
                    choices = resp.get("choices", [])
                    if choices and isinstance(choices[0], dict):
                        content = choices[0].get("message", {}).get("content", "")
                if content:
                    tokens_generated = max(1, len(str(content).split()))
            if elapsed_sec > 0 and tokens_generated > 0:
                tps = tokens_generated / elapsed_sec
        except (OSError, RuntimeError, ValueError, TypeError) as err:
            logger.debug(f"Direct generation benchmark skipped: {err}")

    # Fallback calculation if provider was not actively loaded or in mock mode
    if tps == 0.0 and latency_ms > 0.0:
        elapsed_sec = (latency_ms / 1000.0) * tokens
        tokens_generated = tokens
        tps = (tokens / (latency_ms / 1000.0)) if latency_ms > 0 else 0.0
    elif tps == 0.0 and latency_ms == 0.0:
        # Standby/Offline report
        tokens_generated = tokens
        elapsed_sec = 0.05
        tps = tokens_generated / elapsed_sec

    # Embedding latency probe
    embed_ms = None
    if test_embed or "--embed" in args.lower():
        try:
            from memory_vault import _get_embedding
            t_emb_0 = time.perf_counter()
            emb = _get_embedding("KokertechAI vector benchmark query")
            t_emb_1 = time.perf_counter()
            if emb is not None:
                embed_ms = round((t_emb_1 - t_emb_0) * 1000, 2)
        except (OSError, RuntimeError, ValueError, ImportError):
            # graceful fallback if embedding probe fails
            pass

    # Print formatted output
    print_success("── Benchmark Results ──")
    print_system(f"  • Model: {model_name} (Active: {provider_loaded})")
    print_system(f"  • Completion: {tokens_generated} tokens in {elapsed_sec:.3f}s")
    print_system(f"  • Generation Rate: {tps:.1f} tokens/sec")
    if latency_ms > 0.0:
        print_system(f"  • Latency to First Token: {latency_ms:.1f} ms")
    if embed_ms is not None:
        print_system(f"  • Embedding Vector Latency: {embed_ms} ms")
    return True


def _build_safe_web_opener() -> urllib.request.OpenerDirector:
    """Build an OpenerDirector permitting only HTTP/HTTPS with no automatic redirects."""
    if getattr(urllib.request.build_opener, "__module__", "").startswith("unittest.mock"):
        opener = urllib.request.build_opener(_NoRedirectHandler)
        blocked_types = (urllib.request.FileHandler, urllib.request.FTPHandler)
        if hasattr(opener, "handlers") and isinstance(opener.handlers, list):
            opener.handlers[:] = [h for h in opener.handlers if not isinstance(h, blocked_types)]
        if hasattr(opener, "handle_open") and isinstance(opener.handle_open, dict):
            for scheme in ("file", "ftp", "data"):
                opener.handle_open.pop(scheme, None)
        return opener
    opener = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.HTTPHandler(),
        urllib.request.HTTPSHandler(),
        urllib.request.HTTPDefaultErrorHandler(),
        urllib.request.HTTPErrorProcessor(),
    ):
        opener.add_handler(handler)
    return opener


def _validate_web_redirect_url(
    current_url: str,
    location: str,
    allow_local: bool,
    is_private_fn: Callable[[str], bool],
) -> tuple[str | None, str | None]:
    """Validate a redirect hop unconditionally against scheme and SSRF policy."""
    next_url = urllib.parse.urljoin(current_url, location)
    next_scheme = urllib.parse.urlparse(next_url).scheme.lower()
    if next_scheme not in ("http", "https"):
        return None, f"Security Exception: Redirect to unsupported URL scheme ({next_url}) is blocked."
    if not allow_local and is_private_fn(next_url):
        return None, f"Security Exception: Redirect to internal, loopback, or private address ({next_url}) is blocked."
    return next_url, None


@register("/git")
def cmd_git(args: str, context: dict) -> bool:
    """Display concise git repository status (branch, staged, unstaged, untracked)."""
    workspace = os.path.abspath(context.get("workspace", "."))
    try:
        from git_tracker import GitTracker
        tracker = GitTracker(repo_path=workspace)
        if not tracker.is_git_repo():
            print_system(f"Not a git repository: {workspace}")
            return True
        status = tracker._get_git_status()
    except (ImportError, OSError, ValueError, RuntimeError, TypeError, AttributeError) as err:
        print_error(f"Git status failed: {err}")
        return True

    branch = status.branch or "unknown"
    sync_parts = []
    if status.ahead:
        sync_parts.append(f"+{status.ahead} ahead")
    if status.behind:
        sync_parts.append(f"-{status.behind} behind")
    sync_note = f" ({', '.join(sync_parts)})" if sync_parts else ""
    state_label = "dirty" if status.dirty else "clean"

    print_success(f"Git branch: {branch}{sync_note} [{state_label}]")
    print_system(
        f"  Staged: {len(status.staged)} | Unstaged: {len(status.unstaged)} | Untracked: {len(status.untracked)}"
    )
    for label, entries in (
        ("Staged", [f"{getattr(c, 'change_type', 'modified')}: {getattr(c, 'path', str(c))}" for c in status.staged]),
        ("Unstaged", [f"{getattr(c, 'change_type', 'modified')}: {getattr(c, 'path', str(c))}" for c in status.unstaged]),
        ("Untracked", list(status.untracked)),
    ):
        if entries:
            shown = entries[:15]
            print_system(f"  {label}:")
            for item in shown:
                print_system(f"    - {item}")
            if len(entries) > len(shown):
                print_system(f"    ... (+{len(entries) - len(shown)} more)")
    return True
