"""cli.handlers.audit_handlers — Audit and repository scanning command handlers [REW-8]."""

import logging
import os
from cli.formatting import print_audit_report, print_error, print_tree
from cli.handlers.base import default_registry

logger = logging.getLogger(__name__)


@default_registry.register("/audit")
def cmd_audit(args: str, context: dict) -> bool:
    """Audit the last interaction between user and assistant."""
    history = context.get("chat_history", [])
    last_user = ""
    last_ai = ""
    for m in reversed(history):
        if m.get("role") == "assistant" and not last_ai:
            last_ai = m.get("content", "")
        if m.get("role") == "user" and not last_user:
            last_user = m.get("content", "")
        if last_user and last_ai:
            break

    if not last_ai:
        print_error("No AI response to audit.")
        return True

    try:
        from cognitive_auditor import audit_interaction
        report = audit_interaction(last_user, last_ai)
        context["last_audit_report"] = report
        print_audit_report(report)
    except (ImportError, ValueError, RuntimeError, OSError, TypeError, KeyError, AttributeError) as e:
        print_error(f"Audit failed: {e}")
    return True


@default_registry.register("/scan")
def cmd_scan(args: str, context: dict) -> bool:
    """Scan and print directory tree for target path or workspace."""
    ws = os.path.abspath(context.get("workspace", "."))
    raw_target = args.strip() or ws
    full_target = os.path.abspath(raw_target) if os.path.isabs(raw_target) else os.path.abspath(os.path.join(ws, raw_target))

    from config import is_within_workspace
    if not is_within_workspace(full_target, ws):
        print_error(f"Security: Target path '{raw_target}' is outside workspace.")
        return True

    if not os.path.exists(full_target):
        print_error(f"Path not found: {raw_target}")
        return True

    if not os.path.isdir(full_target):
        file_desc = f"{os.path.basename(full_target)} (file, {os.path.getsize(full_target)} bytes)"
        print_tree(file_desc, full_target)
        context["pending_input"] = (
            f"Here is the target file at {full_target}:\n\n{file_desc}\n\n"
            f"Please analyze this file.")
        return False

    def _tree(dirpath: str, prefix: str = "", max_depth: int = 3, depth: int = 0) -> list:
        if depth > max_depth:
            return [f"{prefix}..."]
        try:
            entries = sorted(os.listdir(dirpath))
        except PermissionError:
            return [f"{prefix}[denied]"]
        except (FileNotFoundError, NotADirectoryError, OSError):
            return [f"{prefix}[unavailable]"]
        lines = []
        for i, entry in enumerate(entries):
            if entry.startswith(".") or entry == "__pycache__":
                continue
            full = os.path.join(dirpath, entry)
            if not is_within_workspace(os.path.realpath(full), ws):
                continue
            is_last = i == len(entries) - 1
            connector = "└── " if is_last else "├── "
            if os.path.isdir(full) and not os.path.islink(full):
                lines.append(f"{prefix}{connector}{entry}/")
                sub_prefix = prefix + ("    " if is_last else "│   ")
                lines.extend(_tree(full, sub_prefix, max_depth, depth + 1))
            else:
                lines.append(f"{prefix}{connector}{entry}")
        return lines

    tree_lines = _tree(full_target)
    tree_text = "\n".join(tree_lines[:60])
    print_tree(tree_text, full_target)
    context["pending_input"] = (
        f"Here is the directory tree for {full_target}:\n\n{tree_text}\n\n"
        f"Please analyze this structure.")
    return False
