"""services/tool_execution_service.py — Local Sandboxed Tool Execution & Native OS Virtualization.

Realm 4: Local Sandboxed Tool Execution & Native OS Virtualization.
Enforces Zero-Trust Invariants:
1. Sandboxed Subprocess Execution with RSS memory limits and process-tree cleanup.
2. CommandPolicyGuard screening (regex + AST) for destructive commands with HITL confirmation.
3. Strict path containment defense (workspace directory sandboxing).
4. Windowless execution (CREATE_NO_WINDOW = 0x08000000) preventing Windows console flashes.
5. Native OS diagnostics (CPU, RAM, Disks, Battery, Uptime) via non-blocking queries.
"""

from __future__ import annotations

import ast
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from enum import Enum
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple, Union

from config import CONFIG, WORKSPACE_DIR
from logging_config import get_logger
from scripts import safe_subprocess

logger = get_logger(name="ToolExecutionService")

# Windows process creation flag to prevent console window popup
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if sys.platform == "win32" else 0

# psutil availability
_PSUTIL_AVAILABLE = False
try:
    import psutil
    _PSUTIL_AVAILABLE = True
except ImportError:
    pass


class RiskLevel(str, Enum):
    """Command safety classification."""
    SAFE = "SAFE"
    CAUTION = "CAUTION"
    DESTRUCTIVE = "DESTRUCTIVE"


@dataclass
class ToolExecutionResult:
    """Standardized result of a sandboxed tool or command execution."""
    stdout: str = ""
    stderr: str = ""
    exit_code: int = 0
    duration_ms: float = 0.0
    memory_peak_mb: float = 0.0
    status: str = "success"  # "success", "timeout", "memory_limit_exceeded", "policy_blocked", "error"
    sandboxed: bool = True
    error_message: Optional[str] = None
    command: str = ""

    @property
    def ok(self) -> bool:
        """True if execution completed without policy block, error, or non-zero exit."""
        return self.status == "success" and self.exit_code == 0

    def to_dict(self) -> Dict[str, Any]:
        """Convert result to dictionary."""
        d = asdict(self)
        d["ok"] = self.ok
        return d


class CommandPolicyGuard:
    """Deterministic security filter and AST guard for CLI commands and Python scripts."""

    # Blacklist patterns for destructive operations (case-insensitive regex)
    _DESTRUCTIVE_PATTERNS = [
        # Disk formatting and volume wipes
        re.compile(r"\bformat(?:\.com|\.exe)?\s+(?:[a-zA-Z]:|/[qQxXvVfFsS]\b)", re.IGNORECASE),
        re.compile(r"\bdiskpart\b", re.IGNORECASE),
        re.compile(r"\bclean\s+all\b", re.IGNORECASE),
        # Recursive directory removal on root or system drives
        re.compile(r"\b(rmdir|rd)\b\s+/(s|s\s+/q|q\s+/s)", re.IGNORECASE),
        re.compile(r"\bdel\b\s+/[fFqQsS]+.*[a-zA-Z]:\\", re.IGNORECASE),
        re.compile(r"\bRemove-Item\b.*(-Recurse|-r).*(-Force|-f)?\s+([A-Za-z]:\\|\$env:|/|\\)", re.IGNORECASE),
        re.compile(r"\brm\b\s+-r[fF]?\s+(/|[a-zA-Z]:\\|\*)", re.IGNORECASE),
        # Registry destruction
        re.compile(r"\breg\b\s+(delete)\s+[\"']?HK(LM|CU|CR|U|CC)", re.IGNORECASE),
        re.compile(r"\bRemove-ItemProperty\b.*HK(LM|CU|CR|U|CC)", re.IGNORECASE),
        # Windows Defender & Firewall neutralization
        re.compile(r"\bSet-MpPreference\b.*-DisableRealtimeMonitoring", re.IGNORECASE),
        re.compile(r"\bnetsh\b\s+advfirewall\s+set.*state\s+off", re.IGNORECASE),
        re.compile(r"\bStop-Service\b.*(WinDefend|MpsSvc|wuauserv)", re.IGNORECASE),
        # Critical process termination
        re.compile(r"\btaskkill\b.*/im\s+(csrss|lsass|smss|services|svchost)\.exe", re.IGNORECASE),
        re.compile(r"\bStop-Process\b.*-Name\s+(csrss|lsass|smss|services|svchost)", re.IGNORECASE),
        # Fork bombs
        re.compile(r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;:", re.IGNORECASE),
        # Encoded PowerShell payload bypasses
        re.compile(r"\b(?:powershell|pwsh)(?:\.exe)?\b.*\s-(?:e|ec|enc|encodedcommand)\s+[A-Za-z0-9+/=]{8,}", re.IGNORECASE),
    ]

    # Cautionary patterns (file modifications, installs, git state mutations)
    _CAUTION_PATTERNS = [
        re.compile(r"\bpip\b\s+install\b", re.IGNORECASE),
        re.compile(r"\bnpm\b\s+install\b", re.IGNORECASE),
        re.compile(r"\bgit\b\s+(commit|push|checkout|reset|rebase|clean)\b", re.IGNORECASE),
        re.compile(r"\b(mkdir|md|New-Item)\b", re.IGNORECASE),
        re.compile(r"\b(del|Remove-Item|rm)\b", re.IGNORECASE),
        re.compile(r"\b(copy|cp|move|mv|xcopy|robocopy)\b", re.IGNORECASE),
    ]

    @classmethod
    def screen_command(cls, command: str) -> Tuple[RiskLevel, str]:
        """Classify command risk level and return explanation."""
        if not command or not command.strip():
            return RiskLevel.SAFE, "Empty command"

        cmd_str = command.strip()

        for pat in cls._DESTRUCTIVE_PATTERNS:
            match = pat.search(cmd_str)
            if match:
                return (
                    RiskLevel.DESTRUCTIVE,
                    f"Blocked destructive pattern '{match.group(0)}' detected in command",
                )

        for pat in cls._CAUTION_PATTERNS:
            match = pat.search(cmd_str)
            if match:
                return (
                    RiskLevel.CAUTION,
                    f"Caution pattern '{match.group(0)}' detected in command",
                )

        return RiskLevel.SAFE, "Command passed security heuristic"

    _DANGEROUS_PY_MODULES = frozenset({
        "ctypes", "importlib", "pty", "winreg", "subprocess", "os", "shutil",
        "runpy", "socket", "io", "_io", "pathlib", "webbrowser", "pickle",
        "builtins", "sys", "urllib", "http", "posix", "nt", "_winapi", "msvcrt",
        "sqlite3", "_sqlite3", "shelve", "marshal", "zipfile", "tarfile",
        "gzip", "bz2", "lzma", "tempfile", "dbm", "fileinput", "ftplib",
        "smtplib", "poplib", "imaplib", "telnetlib", "xmlrpc",
    })
    _DANGEROUS_PY_DUNDERS = frozenset({
        "__builtins__", "__subclasses__", "__globals__", "__code__",
        "__closure__", "__mro__", "__bases__", "__base__", "__class__",
        "__dict__", "__import__", "__loader__", "__spec__",
    })
    _DANGEROUS_FIRST_CLASS_BUILTINS = frozenset({
        "eval", "exec", "compile", "__import__", "open",
        "getattr", "setattr", "delattr", "globals", "locals", "vars",
    })
    _UNAMBIGUOUS_DANGEROUS_ATTRS = frozenset({
        "rmtree", "rmdir", "unlink", "write_text", "write_bytes",
        "popen", "startfile", "check_output", "check_call",
        "getoutput", "getstatusoutput", "run_path", "run_module",
        "FileHandler", "RotatingFileHandler", "TimedRotatingFileHandler",
    })
    _DANGEROUS_PY_NAMES = frozenset({
        "rmtree", "system", "unlink", "remove", "rmdir", "write_text", "write_bytes",
        "popen", "startfile", "check_output", "check_call",
        "getoutput", "getstatusoutput", "run_path", "run_module",
        "FileHandler", "RotatingFileHandler", "TimedRotatingFileHandler",
        "logging.FileHandler", "logging.handlers.RotatingFileHandler",
        "logging.handlers.TimedRotatingFileHandler",
        "shutil.rmtree", "shutil.move", "shutil.copy", "shutil.copy2",
        "shutil.copyfile", "shutil.copytree", "shutil.chown",
        "shutil.make_archive", "shutil.unpack_archive",
        "os.system", "os.popen", "os.startfile", "os.unlink", "os.remove",
        "os.rmdir", "os.removedirs", "os.rename", "os.replace", "os.open",
        "os.chmod", "os.chown", "os.kill", "os.fork",
        "posix.system", "posix.popen", "nt.system", "nt.popen",
        "Path.unlink", "Path.rmdir", "Path.write_text", "Path.write_bytes",
        "pathlib.Path.unlink", "pathlib.Path.rmdir",
        "pathlib.Path.write_text", "pathlib.Path.write_bytes",
        "subprocess.Popen", "subprocess.call", "subprocess.run",
        "subprocess.check_output", "subprocess.check_call",
        "subprocess.getoutput", "subprocess.getstatusoutput",
        "runpy.run_path", "runpy.run_module",
        "io.open", "io.FileIO", "_io.open", "_io.FileIO",
        "eval", "exec", "compile", "__import__", "importlib.import_module",
        "import_module", "builtins.__import__", "builtins.open",
        "builtins.eval", "builtins.exec", "builtins.compile",
        "getattr", "setattr", "delattr", "globals", "locals", "vars",
        "builtins.getattr", "builtins.setattr", "builtins.delattr",
        "ctypes.CDLL", "ctypes.WinDLL", "ctypes.windll", "ctypes.cdll",
    })
    _DANGEROUS_PY_PREFIXES = (
        "os.spawn", "os.exec", "posix.spawn", "posix.exec",
        "shutil.copy", "pathlib.Path.write_", "Path.write_",
    )
    _ALLOWED_OPEN_READ_CHARS = frozenset("rbtU")

    @classmethod
    def _screen_open_call(cls, node: ast.Call) -> Optional[str]:
        """Return a block reason if an open() call uses a write or non-constant mode."""
        for arg in node.args:
            if isinstance(arg, ast.Starred):
                return "Prohibited dynamic starred argument in open() call"
        mode_node = node.args[1] if len(node.args) >= 2 else None
        for kw in node.keywords:
            if kw.arg is None:
                return "Prohibited dynamic **kwargs in open() call"
            if kw.arg == "mode":
                mode_node = kw.value
        if mode_node is None:
            return None
        if not isinstance(mode_node, ast.Constant) or not isinstance(mode_node.value, str):
            return "Prohibited non-constant file mode in open() call"
        mode_val = mode_node.value
        if not mode_val or any(ch not in cls._ALLOWED_OPEN_READ_CHARS for ch in mode_val):
            return f"Prohibited file write mode '{mode_val}' in open() call"
        return None

    @classmethod
    def _screen_call_node(cls, node: ast.Call, import_map: Dict[str, str]) -> Optional[str]:
        """Inspect a single ast.Call node and return a block reason if dangerous."""
        if isinstance(node.func, ast.Subscript):
            return "Prohibited subscript call detected in Python AST"

        resolved_names: set[str] = set()
        if isinstance(node.func, ast.Name):
            raw_id = node.func.id
            resolved_names.add(raw_id)
            if raw_id in import_map:
                resolved_names.add(import_map[raw_id])
            if raw_id == "open" or import_map.get(raw_id) in ("builtins.open", "io.open", "_io.open"):
                open_err = cls._screen_open_call(node)
                if open_err:
                    return open_err
        elif isinstance(node.func, ast.Attribute):
            attr = node.func.attr
            val = node.func.value
            if isinstance(val, ast.Subscript):
                return f"Prohibited subscript attribute call '.{attr}()' detected in Python AST"
            if attr in cls._UNAMBIGUOUS_DANGEROUS_ATTRS or attr.startswith("write_"):
                resolved_names.add(attr)
            if isinstance(val, ast.Name):
                mod_alias = val.id
                mod_real = import_map.get(mod_alias, mod_alias)
                resolved_names.add(f"{mod_alias}.{attr}")
                resolved_names.add(f"{mod_real}.{attr}")

        matched = resolved_names & cls._DANGEROUS_PY_NAMES
        if not matched:
            matched = {
                name for name in resolved_names
                if name.startswith(cls._DANGEROUS_PY_PREFIXES)
            }
        if matched:
            call_label = sorted(matched, key=len, reverse=True)[0]
            return f"Prohibited call '{call_label}' detected in Python AST"
        return None

    @classmethod
    def screen_python_code(cls, code: str) -> Tuple[RiskLevel, str]:
        """Parse Python AST to inspect for prohibited dangerous operations."""
        if not code or not code.strip():
            return RiskLevel.SAFE, "Empty code"

        try:
            tree = ast.parse(code)
        except (SyntaxError, ValueError) as e:
            return RiskLevel.DESTRUCTIVE, f"Python SyntaxError: {e}"

        # Track imported names and aliases to resolve direct/aliased calls
        import_map: Dict[str, str] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    asname = alias.asname or alias.name
                    import_map[asname] = alias.name
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                for alias in node.names:
                    asname = alias.asname or alias.name
                    import_map[asname] = f"{mod}.{alias.name}" if mod else alias.name

        # 1. Inspect AST nodes for dangerous dunders, calls, open() modes, and subscript traversal
        direct_call_funcs = {
            id(node.func)
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        }
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id in cls._DANGEROUS_PY_DUNDERS:
                return (
                    RiskLevel.DESTRUCTIVE,
                    f"Prohibited dunder identifier '{node.id}' detected in Python AST",
                )
            if (
                isinstance(node, ast.Name)
                and isinstance(node.ctx, ast.Load)
                and id(node) not in direct_call_funcs
                and (
                    node.id in cls._DANGEROUS_FIRST_CLASS_BUILTINS
                    or import_map.get(node.id) in cls._DANGEROUS_PY_NAMES
                )
            ):
                return (
                    RiskLevel.DESTRUCTIVE,
                    f"Prohibited indirect builtin reference '{node.id}' detected in Python AST",
                )
            if isinstance(node, ast.Attribute) and node.attr in cls._DANGEROUS_PY_DUNDERS:
                return (
                    RiskLevel.DESTRUCTIVE,
                    f"Prohibited dunder attribute '{node.attr}' detected in Python AST",
                )
            if isinstance(node, ast.Call):
                call_err = cls._screen_call_node(node, import_map)
                if call_err:
                    return RiskLevel.DESTRUCTIVE, call_err

        # 2. Enforce dangerous stdlib module import blocklist (defense-in-depth)
        for mod_target in import_map.values():
            top_mod = mod_target.split(".", 1)[0]
            if top_mod in cls._DANGEROUS_PY_MODULES:
                return (
                    RiskLevel.DESTRUCTIVE,
                    f"Prohibited module import '{mod_target}' detected in Python AST",
                )

        # 3. Run regex screen over raw code for shell commands embedded in strings
        risk, reason = cls.screen_command(code)
        if risk == RiskLevel.DESTRUCTIVE:
            return risk, reason

        return RiskLevel.SAFE, "Python AST passed security screen"

    def is_safe_to_execute(
        self,
        command: str,
        allow_destructive: bool = False,
        confirmed: bool = False,
    ) -> Tuple[bool, str, RiskLevel]:
        """Evaluate if command can proceed based on policy and HITL confirmation."""
        risk, reason = self.screen_command(command)

        if risk == RiskLevel.DESTRUCTIVE:
            hitl_required = CONFIG.get("tool_require_hitl_for_destructive", True)
            if hitl_required and not (allow_destructive or confirmed):
                msg = (
                    f"Blocked by CommandPolicyGuard: Destructive command requires explicit "
                    f"HITL confirmation (--allow-destructive or confirmed=True). Reason: {reason}"
                )
                return False, msg, risk
            return True, f"Destructive command approved via HITL confirmation. Reason: {reason}", risk

        return True, reason, risk


def tail_read_jsonl(file_path: str, limit: int = 100, chunk_size: int = 8192) -> List[Dict[str, Any]]:
    """Efficiently read the last `limit` JSON lines from a file by seeking backwards from EOF [ENH-39].

    Avoids loading multi-megabyte JSONL files into memory. Reads in chunks from EOF backwards,
    splits on newline boundaries, decodes UTF-8, and parses records with json.loads.

    Args:
        file_path: Path to JSONL file.
        limit: Maximum number of recent entries to return (default 100).
        chunk_size: Backward read chunk size in bytes (default 8192).

    Returns:
        List of parsed dict entries, ordered from most recent to oldest.
    """
    if not file_path or not os.path.isfile(file_path) or limit <= 0:
        return []

    lines: List[str] = []
    try:
        with open(file_path, "rb") as f:
            f.seek(0, os.SEEK_END)
            file_size = f.tell()
            if file_size == 0:
                return []

            buffer = bytearray()
            pos = file_size

            while pos > 0 and len(lines) < limit:
                read_size = min(chunk_size, pos)
                pos -= read_size
                f.seek(pos)
                chunk = f.read(read_size)
                buffer = chunk + buffer

                # Split buffer by newlines
                split_lines = buffer.split(b"\n")
                if pos > 0:
                    buffer = split_lines[0]
                    complete_lines = split_lines[1:]
                else:
                    complete_lines = split_lines
                    buffer = bytearray()

                for raw_line in reversed(complete_lines):
                    line_str = raw_line.decode("utf-8", errors="replace").strip()
                    if line_str:
                        lines.append(line_str)
                        if len(lines) >= limit:
                            break

        results: List[Dict[str, Any]] = []
        for line in lines:
            try:
                data = json.loads(line)
                if isinstance(data, dict):
                    results.append(data)
            except (json.JSONDecodeError, ValueError, TypeError):
                # intentional: skip corrupted lines gracefully
                continue
        return results
    except (OSError, PermissionError) as err:
        logger.debug(f"tail_read_jsonl failed (non-fatal): {err}")
        return []


class ToolExecutionService:
    """Manages sandboxed subprocess execution, command screening, and native OS virtualization."""

    def __init__(self, workspace: Optional[str] = None) -> None:
        self.workspace = os.path.abspath(workspace or WORKSPACE_DIR)
        self.policy_guard = CommandPolicyGuard()
        self._audit_lock = threading.Lock()
        self._audit_log_path = os.path.join(self.workspace, "data", "tool_execution_audit.jsonl")

    def audit_log(self, event_type: str, details: Dict[str, Any]) -> None:
        """Thread-safe append of execution event to JSONL audit log."""
        if not CONFIG.get("tool_execution_audit_log", True):
            return
        try:
            os.makedirs(os.path.dirname(self._audit_log_path), exist_ok=True)
            record = {
                "ts": datetime.now(timezone.utc).isoformat(),
                "event": event_type,
                **details,
            }
            with self._audit_lock, open(self._audit_log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(record, default=str) + "\n")
        except (OSError, TypeError, ValueError) as err:
            logger.debug(f"ToolExecutionService audit log failed (non-fatal): {err}")

    def read_recent_audit_entries(self, limit: int = 100) -> List[Dict[str, Any]]:
        """Read recent audit entries from JSONL audit log using tail seeking [ENH-39]."""
        with self._audit_lock:
            return tail_read_jsonl(self._audit_log_path, limit=limit)

    def check_path_containment(
        self,
        target_path: str,
        allowed_dirs: Optional[List[str]] = None,
        allow_root: bool = False,
    ) -> bool:
        """Verify that target_path resides within one of the allowed directories.

        When allow_root is False (default), targeting the root directory itself is
        rejected per Zero-Trust Invariant 7.
        """
        if not target_path:
            return False
        try:
            resolved_target = Path(target_path).resolve()
            search_roots = allowed_dirs or [self.workspace]
            for root in search_roots:
                resolved_root = Path(root).resolve()
                if resolved_target == resolved_root:
                    return allow_root
                if resolved_target.is_relative_to(resolved_root):
                    return True
            return False
        except (OSError, ValueError):
            return False

    def execute_sandboxed_command(
        self,
        cmd: Union[str, List[str]],
        shell: str = "powershell",
        timeout: Optional[int] = None,
        memory_mb: Optional[int] = None,
        cwd: Optional[str] = None,
        allow_destructive: bool = False,
        confirmed: bool = False,
        enforce_containment: bool = False,
    ) -> ToolExecutionResult:
        """Execute a system command within strict timeout and memory boundaries."""
        t0 = time.time()
        cmd_str = cmd if isinstance(cmd, str) else " ".join(cmd)

        # 1. Policy screening
        safe, reason, risk = self.policy_guard.is_safe_to_execute(
            cmd_str,
            allow_destructive=allow_destructive,
            confirmed=confirmed,
        )
        if not safe:
            self.audit_log("blocked", {"command": cmd_str, "reason": reason, "risk": risk.value})
            return ToolExecutionResult(
                command=cmd_str,
                status="policy_blocked",
                exit_code=-1,
                error_message=reason,
                sandboxed=True,
                duration_ms=round((time.time() - t0) * 1000, 2),
            )

        # 2. Path containment check
        work_dir = os.path.abspath(cwd or self.workspace)
        if enforce_containment and not self.check_path_containment(work_dir, allow_root=True):
            err_msg = f"Path containment violation: '{work_dir}' is outside allowed directories."
            self.audit_log("containment_violation", {"command": cmd_str, "cwd": work_dir})
            return ToolExecutionResult(
                command=cmd_str,
                status="policy_blocked",
                exit_code=-1,
                error_message=err_msg,
                sandboxed=True,
                duration_ms=round((time.time() - t0) * 1000, 2),
            )

        # 3. Formulate command list
        if isinstance(cmd, list):
            exec_args = cmd
        else:
            if shell == "powershell":
                exec_args = [
                    "powershell",
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-Command",
                    cmd,
                ]
            elif shell == "cmd":
                exec_args = ["cmd", "/c", cmd]
            else:
                exec_args = [cmd]

        effective_timeout = timeout or int(CONFIG.get("tool_sandbox_timeout_s", 30))
        effective_memory_mb = memory_mb or int(CONFIG.get("tool_sandbox_memory_mb", 512))

        self.audit_log("start", {
            "command": cmd_str,
            "timeout": effective_timeout,
            "memory_mb": effective_memory_mb,
            "cwd": work_dir,
        })

        try:
            sensitive_markers = ("API_KEY", "SECRET", "TOKEN", "PASSWORD", "CREDENTIAL", "PRIVATE_KEY")
            scrubbed_env = {
                k: v for k, v in os.environ.items()
                if not any(m in k.upper() for m in sensitive_markers)
            }
            for var in ("PYTHONPATH", "PYTHONHOME"):
                scrubbed_env.pop(var, None)

            res = safe_subprocess.run_with_limits(
                exec_args,
                timeout=effective_timeout,
                memory_mb=effective_memory_mb,
                cwd=work_dir,
                env=scrubbed_env,
                creationflags=_CREATE_NO_WINDOW,
            )
            elapsed_ms = round((time.time() - t0) * 1000, 2)
            stdout = res.stdout.strip() if res.stdout else ""
            stderr = res.stderr.strip() if res.stderr else ""

            self.audit_log("done", {
                "command": cmd_str,
                "exit_code": res.returncode,
                "duration_ms": elapsed_ms,
            })

            return ToolExecutionResult(
                command=cmd_str,
                stdout=stdout,
                stderr=stderr,
                exit_code=res.returncode,
                duration_ms=elapsed_ms,
                status="success" if res.returncode == 0 else "error",
                sandboxed=True,
            )

        except subprocess.TimeoutExpired:
            elapsed_ms = round((time.time() - t0) * 1000, 2)
            self.audit_log("timeout", {"command": cmd_str, "timeout": effective_timeout})
            return ToolExecutionResult(
                command=cmd_str,
                status="timeout",
                exit_code=-1,
                error_message=f"Command execution timed out after {effective_timeout}s",
                sandboxed=True,
                duration_ms=elapsed_ms,
            )

        except safe_subprocess.MemoryLimitExceeded as e:
            elapsed_ms = round((time.time() - t0) * 1000, 2)
            self.audit_log("memory_kill", {"command": cmd_str, "memory_mb": e.memory_mb})
            return ToolExecutionResult(
                command=cmd_str,
                status="memory_limit_exceeded",
                exit_code=-1,
                memory_peak_mb=e.rss_mb if e.rss_mb >= 0 else effective_memory_mb,
                error_message=f"Process killed: exceeded memory ceiling of {e.memory_mb} MB",
                sandboxed=True,
                duration_ms=elapsed_ms,
            )

        except (OSError, RuntimeError, ValueError) as err:
            elapsed_ms = round((time.time() - t0) * 1000, 2)
            self.audit_log("error", {"command": cmd_str, "error": str(err)})
            return ToolExecutionResult(
                command=cmd_str,
                status="error",
                exit_code=-1,
                error_message=str(err),
                sandboxed=True,
                duration_ms=elapsed_ms,
            )

    def execute_python_script(
        self,
        code: str,
        filename: str = "temp_script.py",
        timeout: Optional[int] = None,
        memory_mb: Optional[int] = None,
        cwd: Optional[str] = None,
        allow_destructive: bool = False,
        confirmed: bool = False,
        use_docker: bool = False,
        image: str = "python:3.11-slim",
    ) -> ToolExecutionResult:
        """Execute a Python script in a controlled scratch directory or Docker container."""
        t0 = time.time()

        # 1. Screen Python code via AST
        risk, reason = self.policy_guard.screen_python_code(code)
        if risk == RiskLevel.DESTRUCTIVE:
            hitl_required = CONFIG.get("tool_require_hitl_for_destructive", True)
            if hitl_required and not (allow_destructive or confirmed):
                msg = f"Blocked by CommandPolicyGuard: {reason}"
                self.audit_log("script_blocked", {"reason": reason, "filename": filename})
                return ToolExecutionResult(
                    command=f"python {filename}",
                    status="policy_blocked",
                    exit_code=-1,
                    error_message=msg,
                    sandboxed=True,
                    duration_ms=round((time.time() - t0) * 1000, 2),
                )

        # 2. Docker path if requested and enabled
        if use_docker and CONFIG.get("docker_sandbox_enabled", False):
            try:
                from docker_sandbox import (
                    SandboxConfig,
                    execute_code,
                    is_allowed_docker_image,
                    is_docker_available,
                )
                if not is_allowed_docker_image(image):
                    err_msg = f"Docker image '{image}' is not in the allowed sandbox image allowlist."
                    self.audit_log("script_blocked", {"reason": err_msg, "filename": filename})
                    return ToolExecutionResult(
                        command=f"docker python {filename}",
                        status="policy_blocked",
                        exit_code=-1,
                        error_message=err_msg,
                        sandboxed=True,
                        duration_ms=round((time.time() - t0) * 1000, 2),
                    )
                if is_docker_available():
                    cfg = SandboxConfig(timeout=timeout or 30, image=image)
                    docker_res = execute_code(code, config=cfg)
                    elapsed_ms = round((time.time() - t0) * 1000, 2)
                    return ToolExecutionResult(
                        command=f"docker python {filename}",
                        stdout=docker_res.stdout,
                        stderr=docker_res.stderr,
                        exit_code=docker_res.exit_code,
                        duration_ms=elapsed_ms,
                        status="success" if docker_res.exit_code == 0 and not docker_res.error else "error",
                        error_message=docker_res.error or None,
                        sandboxed=True,
                    )
                logger.warning("Docker daemon unavailable; falling back to AST-screened local sandbox")
            except (ImportError, OSError, RuntimeError) as e:
                logger.warning(f"Docker sandbox unavailable, falling back to local: {e}")

        # 3. Local isolated execution
        import tempfile
        sanitized_name = os.path.basename(filename) or "temp_script.py"
        if not sanitized_name.endswith(".py"):
            sanitized_name += ".py"
        scratch_dir = os.path.join(self.workspace, "_scratch")
        os.makedirs(scratch_dir, exist_ok=True)
        script_path = ""

        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                dir=scratch_dir,
                prefix="exec_",
                suffix=f"_{sanitized_name}",
                delete=False,
                encoding="utf-8",
            ) as f:
                script_path = f.name
                f.write(code)

            import shutil
            py_bin = (
                (shutil.which("python") or shutil.which("python3") or "python")
                if getattr(sys, "frozen", False)
                else sys.executable
            )
            return self.execute_sandboxed_command(
                cmd=[py_bin, script_path],
                timeout=timeout,
                memory_mb=memory_mb,
                cwd=cwd or self.workspace,
                allow_destructive=True,  # already screened above
                enforce_containment=True,
            )
        finally:
            try:
                if os.path.exists(script_path):
                    os.unlink(script_path)
            except OSError:
                pass

    def get_native_system_metrics(self) -> Dict[str, Any]:
        """Inspect native host metrics without spawning external console windows."""
        metrics: Dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "os": sys.platform,
            "psutil_available": _PSUTIL_AVAILABLE,
            "cpu": {},
            "memory": {},
            "disk": {},
            "battery": None,
            "uptime_seconds": 0,
        }

        if not _PSUTIL_AVAILABLE:
            return metrics

        try:
            # CPU
            metrics["cpu"] = {
                "percent": psutil.cpu_percent(interval=None),
                "count_logical": psutil.cpu_count(logical=True),
                "count_physical": psutil.cpu_count(logical=False),
            }

            # Memory
            mem = psutil.virtual_memory()
            metrics["memory"] = {
                "total_mb": round(mem.total / (1024 * 1024), 1),
                "available_mb": round(mem.available / (1024 * 1024), 1),
                "used_mb": round(mem.used / (1024 * 1024), 1),
                "percent": mem.percent,
            }

            # Disks
            disks: Dict[str, Any] = {}
            for part in psutil.disk_partitions(all=False):
                try:
                    usage = psutil.disk_usage(part.mountpoint)
                    disks[part.mountpoint] = {
                        "total_gb": round(usage.total / (1024 ** 3), 2),
                        "used_gb": round(usage.used / (1024 ** 3), 2),
                        "free_gb": round(usage.free / (1024 ** 3), 2),
                        "percent": usage.percent,
                        "fstype": part.fstype,
                    }
                except (PermissionError, OSError):
                    continue
            metrics["disk"] = disks

            # Battery
            battery = psutil.sensors_battery()
            if battery is not None:
                metrics["battery"] = {
                    "percent": battery.percent,
                    "power_plugged": battery.power_plugged,
                    "secsleft": battery.secsleft if battery.secsleft != psutil.POWER_TIME_UNLIMITED else -1,
                }

            # Boot time & Uptime
            boot_time = psutil.boot_time()
            metrics["uptime_seconds"] = round(time.time() - boot_time, 1)

        except (OSError, RuntimeError, AttributeError) as err:
            logger.debug(f"Failed to collect complete native metrics: {err}")

        return metrics


def _reset_tool_execution_service_for_tests() -> None:
    """Reset helper for tests."""
    pass
