"""
safe_subprocess.py -- Strict subprocess timeouts and memory ceiling enforcements.

Provides run_with_limits() as a drop-in replacement for subprocess.run that adds:
  - Hard timeout with process-tree cleanup (no orphaned children on timeout)
  - Memory ceiling monitoring (RSS-based, Windows-compatible via psutil)
  - MemoryLimitExceeded exception distinct from TimeoutExpired

Usage:
  from scripts.safe_subprocess import run_with_limits, MemoryLimitExceeded

  result = run_with_limits(
      ["pytest", "test_file.py"],
      timeout=600,        # 10 min hard limit
      memory_mb=1024,     # kill if RSS > 1 GB
      cwd=".",
  )

Design:
  - Memory monitor runs in a daemon thread polling psutil every 500ms.
  - On timeout or memory kill, the ENTIRE process tree is killed via
    kill_process_tree() -- uses psutil.Process.children(recursive=True).
  - Falls back to bare subprocess.run if psutil is not importable
    (memory_mb is ignored, timeout still enforced via stdlib).
  - Thread-safe: uses threading.Event for coordination between
    the monitoring thread and the main wait loop.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
import threading
from typing import Optional, List, Union

# ---------------------------------------------------------------------------
# psutil availability (optional -- memory features degrade gracefully)
# ---------------------------------------------------------------------------
_PSUTIL_AVAILABLE = False
try:
    import psutil  # noqa: F401 (used via module ref below)
    _PSUTIL_AVAILABLE = True
except ImportError:
    pass

_MEMORY_POLL_INTERVAL_S = 0.5
_PROCESS_TREE_KILL_TIMEOUT_S = 3.0

_BLOCKED_SHELL_EXECUTABLES = frozenset({
    "cmd", "cmd.exe", "command.com",
    "powershell", "powershell.exe", "pwsh", "pwsh.exe",
    "sh", "bash", "zsh", "dash", "csh", "ksh", "fish",
    "wscript", "wscript.exe", "cscript", "cscript.exe",
    "mshta", "mshta.exe",
})

_ALLOWED_STRING_EXECUTABLES = frozenset({
    "python", "python.exe", "python3", "python3.exe", "pythonw", "pythonw.exe",
    "pytest", "pytest.exe", "ruff", "ruff.exe",
    "git", "git.exe",
    "echo", "echo.exe",
    "where", "where.exe", "whoami", "whoami.exe", "hostname", "hostname.exe",
    "docker", "docker.exe",
})


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------

class MemoryLimitExceeded(subprocess.SubprocessError):
    """Raised when a subprocess exceeds its memory ceiling.

    Attributes:
        cmd: The command that was executed.
        memory_mb: The ceiling that was exceeded (in MB).
        rss_mb: The RSS at the time of kill, or -1 if unknown.
    """
    def __init__(self, cmd, memory_mb, rss_mb=-1):
        self.cmd = cmd
        self.memory_mb = memory_mb
        self.rss_mb = rss_mb
        msg = (
            f"Process exceeded memory ceiling of {memory_mb} MB"
            + (f" (RSS: {rss_mb:.1f} MB)" if rss_mb >= 0 else "")
            + f": {cmd}"
        )
        super().__init__(msg)


# ---------------------------------------------------------------------------
# Process tree kill (psutil-backed, Windows-compatible)
# ---------------------------------------------------------------------------

def kill_process_tree(pid: int, timeout: float = _PROCESS_TREE_KILL_TIMEOUT_S) -> bool:
    """Kill a process and all its descendants.

    Returns True if all processes were terminated, False if some survived.
    Gracefully handles psutil not being available (no-op).
    Protects the current running process (os.getpid()) per Invariant 9.
    """
    if not _PSUTIL_AVAILABLE or pid == os.getpid():
        return False
    try:
        parent = psutil.Process(pid)
    except psutil.NoSuchProcess:
        return True  # already gone

    procs = [parent]
    try:
        current_pid = os.getpid()
        procs.extend(p for p in parent.children(recursive=True) if p.pid != current_pid)
    except psutil.NoSuchProcess:
        pass

    # Kill phase
    for p in procs:
        try:
            p.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

    # Wait phase
    try:
        gone, alive = psutil.wait_procs(procs, timeout=timeout)
    except (psutil.Error, OSError):
        # wait_procs can raise on some platforms; treat all survivors as alive
        alive = procs

    # Kill survivors again (force)
    for p in alive:
        try:
            p.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

    return len(alive) == 0


# ---------------------------------------------------------------------------
# Memory monitoring thread
# ---------------------------------------------------------------------------

def _monitor_memory_worker(pid: int, memory_mb: float, stop_event: threading.Event,
                           kill_event: threading.Event,
                           observed_rss: Optional[List[float]] = None):
    """Background daemon thread: poll RSS, set kill_event and kill tree if ceiling breached."""
    try:
        proc = psutil.Process(pid)
    except psutil.NoSuchProcess:
        return

    while not stop_event.is_set():
        try:
            rss_mb = proc.memory_info().rss / (1024 * 1024)
        except psutil.NoSuchProcess:
            return  # process exited normally
        except psutil.AccessDenied:
            # Windows can deny access during teardown; retry once then give up
            stop_event.wait(1.0)
            try:
                rss_mb = proc.memory_info().rss / (1024 * 1024)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                return

        if rss_mb > memory_mb:
            if observed_rss is not None and observed_rss:
                observed_rss[0] = rss_mb
            kill_event.set()
            kill_process_tree(pid)
            return

        stop_event.wait(_MEMORY_POLL_INTERVAL_S)


# ---------------------------------------------------------------------------
# Command validation & argv splitting (never executes via OS shell)
# ---------------------------------------------------------------------------

def _validate_no_shell_metachars(cmd: str) -> None:
    """Reject control characters and unquoted shell metacharacters."""
    if "\x00" in cmd or "\n" in cmd or "\r" in cmd:
        raise ValueError("Command string contains forbidden control characters")

    in_single = False
    in_double = False
    i = 0
    n = len(cmd)
    while i < n:
        ch = cmd[i]
        if ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "'" and not in_double:
            in_single = not in_single
        elif not in_single and not in_double:
            if ch in ("&", "|", ";", ">", "<", "`", "^"):
                raise ValueError(f"Unsafe shell metacharacter in command: {ch!r}")
            if ch == "$" and i + 1 < n and cmd[i + 1] in ("(", "{"):
                raise ValueError("Unsafe shell subshell expansion in command")
        i += 1

    if in_single or in_double:
        raise ValueError("Unterminated quote in command string")


def _split_command_argv(cmd: str) -> List[str]:
    """Split a validated command string into a safe argv list."""
    cleaned = cmd.strip()
    if not cleaned:
        raise ValueError("Command string cannot be empty")
    _validate_no_shell_metachars(cleaned)

    raw_tokens = shlex.split(cleaned, posix=(os.name != "nt"))
    argv: List[str] = []
    for tok in raw_tokens:
        if len(tok) >= 2 and ((tok[0] == '"' and tok[-1] == '"') or (tok[0] == "'" and tok[-1] == "'")):
            tok = tok[1:-1]
        argv.append(tok)

    if not argv:
        raise ValueError("Command string produced empty argv")

    exe_name = os.path.basename(argv[0]).lower()
    if exe_name in _BLOCKED_SHELL_EXECUTABLES:
        raise ValueError(f"Direct shell interpreter invocation is prohibited: {exe_name!r}")

    current_exe = os.path.normcase(os.path.abspath(sys.executable))
    candidate_exe = os.path.normcase(os.path.abspath(argv[0])) if os.path.sep in argv[0] or "/" in argv[0] else ""
    if (
        exe_name not in _ALLOWED_STRING_EXECUTABLES
        and candidate_exe != current_exe
        and not exe_name.startswith("python")
    ):
        raise ValueError(f"Executable {exe_name!r} is not in the safe_subprocess allowlist")
    return argv


def sanitize_shell_command(cmd: Union[str, List[str]]) -> str:
    """Validate and format a command without allowing shell injection [ENH-49].

    If cmd is a sequence of tokens, uses ``subprocess.list2cmdline`` to properly
    quote arguments. If cmd is a string, rejects control characters, unquoted
    shell metacharacters (``&&``, ``||``, ``;``, ``|``, ``>``, ``<``, backticks,
    subshells), and returns the stripped command string.
    """
    if isinstance(cmd, (list, tuple)):
        tokens = [str(tok) for tok in cmd]
        if not tokens:
            raise ValueError("Command sequence cannot be empty")
        return subprocess.list2cmdline(tokens)
    if isinstance(cmd, str):
        cleaned = cmd.strip()
        if not cleaned:
            raise ValueError("Command string cannot be empty")
        _validate_no_shell_metachars(cleaned)
        return cleaned
    raise TypeError(f"cmd must be str or list of str, got {type(cmd).__name__}")


def run_with_limits(
    cmd: Union[str, List[str]],
    *,
    timeout: Optional[float] = None,
    memory_mb: Optional[float] = None,
    cwd: Optional[str] = None,
    env: Optional[dict] = None,
    capture_output: bool = True,
    text: bool = True,
    check: bool = False,
    creationflags: int = 0,
    shell: bool = False,
) -> subprocess.CompletedProcess:
    """Run a subprocess with strict timeout and memory ceiling enforcement.

    Never executes commands via ``shell=True``. Sequence commands run directly
    as ``argv``; string commands are validated against shell metacharacters and
    the executable allowlist, then tokenized into ``argv``.

    On timeout or memory limit exceeded, the ENTIRE process tree is killed
    before the exception is raised (no orphaned children).
    """
    if isinstance(cmd, (list, tuple)):
        if not cmd:
            raise ValueError("Command list cannot be empty")
        argv = [str(tok) for tok in cmd]
        if any("\x00" in tok for tok in argv):
            raise ValueError("Command token contains NUL byte")
        if shell and os.path.basename(argv[0]).lower() in _BLOCKED_SHELL_EXECUTABLES:
            raise ValueError(f"Direct shell interpreter invocation is prohibited: {argv[0]!r}")
    elif isinstance(cmd, str):
        argv = _split_command_argv(cmd)
        if os.path.basename(argv[0]).lower() in ("echo", "echo.exe") and shutil.which(argv[0]) is None:
            argv = [sys.executable, "-c", "import sys; print(' '.join(sys.argv[1:]))", *argv[1:]]
    else:
        raise TypeError(f"cmd must be str or list of str, got {type(cmd).__name__}")

    kwargs = {}
    if capture_output:
        kwargs["stdout"] = subprocess.PIPE
        kwargs["stderr"] = subprocess.PIPE
    if text:
        kwargs["universal_newlines"] = True
    if cwd is not None:
        kwargs["cwd"] = cwd
    if env is not None:
        kwargs["env"] = env
    if creationflags:
        kwargs["creationflags"] = creationflags

    # Launch the process directly without shell=True
    proc = subprocess.Popen(argv, **kwargs)  # noqa: S603

    # Set up memory monitoring if requested AND psutil is available
    stop_event = threading.Event()
    kill_event = threading.Event()
    observed_rss: List[float] = [-1.0]
    monitor_thread = None

    use_memory_monitor = (
        memory_mb is not None
        and memory_mb > 0
        and _PSUTIL_AVAILABLE
        and proc.pid is not None
    )

    if use_memory_monitor:
        monitor_thread = threading.Thread(
            target=_monitor_memory_worker,
            args=(proc.pid, memory_mb, stop_event, kill_event, observed_rss),
            daemon=True,
        )
        monitor_thread.start()

    try:
        # Wait for completion with timeout
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            # Drain OS pipes before process-tree kill and collect zombie
            if proc.pid is not None:
                kill_process_tree(proc.pid)
            if proc.poll() is None:
                try:
                    proc.communicate(timeout=2.0)
                except (subprocess.SubprocessError, OSError):
                    pass
            if proc.poll() is None:
                try:
                    proc.wait(timeout=2.0)
                except (subprocess.TimeoutExpired, subprocess.SubprocessError, OSError):
                    pass
            raise

        # Check memory kill event (monitor thread may have killed the process)
        if kill_event.is_set():
            # Process was killed by memory monitor; collect exit status and drain
            if proc.poll() is None:
                try:
                    proc.communicate(timeout=2.0)
                except (subprocess.SubprocessError, OSError):
                    pass
            if proc.poll() is None:
                try:
                    proc.wait(timeout=2.0)
                except (subprocess.TimeoutExpired, subprocess.SubprocessError, OSError):
                    pass
            raise MemoryLimitExceeded(cmd, memory_mb, rss_mb=observed_rss[0])

    finally:
        # Always stop the memory monitor
        stop_event.set()
        if monitor_thread is not None:
            monitor_thread.join(timeout=1.0)

    # Build result
    result = subprocess.CompletedProcess(
        args=argv,
        returncode=proc.returncode,
        stdout=stdout if capture_output else None,
        stderr=stderr if capture_output else None,
    )

    if check:
        result.check_returncode()

    return result
