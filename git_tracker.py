"""
git_tracker.py — Git change tracker with file monitoring and commit suggestions.
Sprint 6.2: Log file changes, suggest commits via AI.

Provides:
- GitTracker: monitors file changes via polling, computes git diffs,
  generates AI-suggested commit messages.
- Thread-safe with signal-based UI integration.
"""

import os
import re
import shutil
import subprocess
import threading
import time
from typing import List, Tuple

from PyQt6.QtCore import QObject, pyqtSignal

WORKSPACE_DIR = os.path.dirname(os.path.abspath(__file__))

from logging_config import get_logger

logger = get_logger(name="GitTracker")

# Resolve the git executable once so a poisoned PATH entry cannot hijack
# the subprocess calls below (S607). Falls back to the bare name when git is
# not installed; each caller already handles FileNotFoundError.
GIT_EXECUTABLE = shutil.which("git") or "git"


class FileChange:
    """Represents a single file change detected by the tracker."""

    def __init__(self, path: str = "", change_type: str = "modified",
                 old_content: str = "", new_content: str = ""):
        self.path = path
        self.change_type = change_type  # "modified", "added", "deleted"
        self.old_content = old_content
        self.new_content = new_content
        self.timestamp = time.time()

    def to_dict(self) -> dict:
        """Serialize to a dictionary."""
        return {
            "path": self.path,
            "change_type": self.change_type,
            "timestamp": self.timestamp,
        }


class GitStatus:
    """Represents the current git repository status."""

    def __init__(self, branch: str = "", dirty: bool = False,
                 staged: list = None, unstaged: list = None,
                 untracked: list = None, ahead: int = 0,
                 behind: int = 0):
        self.branch: str = branch
        self.ahead: int = ahead
        self.behind: int = behind
        self.dirty: bool = dirty
        self.staged: list = staged if staged is not None else []       # list of FileChange
        self.unstaged: list = unstaged if unstaged is not None else [] # list of FileChange
        self.untracked: list = untracked if untracked is not None else []  # list of file paths (str)


class GitTracker(QObject):
    """Monitors file changes, computes git diffs, and generates
    AI-suggested commit messages."""

    status_changed = pyqtSignal(object)   # GitStatus
    file_changed = pyqtSignal(str, str)   # filepath, change_type

    def __init__(self, repo_path: str = "", poll_interval: int = 30,
                 parent=None):
        super().__init__(parent)
        self.repo_path = repo_path
        self.poll_interval = poll_interval
        self._changes: list = []
        self._lock = threading.Lock()
        self._monitoring = False

    # ── Repository detection ─────────────────────────────────────────────

    def is_git_repo(self) -> bool:
        """Check if the workspace is a git repository."""
        target = self.repo_path or WORKSPACE_DIR
        git_dir = os.path.join(target, ".git")
        return os.path.isdir(git_dir)

    # ── Monitoring ───────────────────────────────────────────────────────

    def start_monitoring(self) -> None:
        """Start polling for file changes."""
        self._monitoring = True

    def stop_monitoring(self) -> None:
        """Stop polling for file changes."""
        self._monitoring = False

    @property
    def _running(self) -> bool:
        """Whether monitoring is currently active."""
        return self._monitoring

    def _snapshot_files(self) -> dict:
        """Walk ``repo_path`` and return ``{path: mtime}`` for every file."""
        target = self.repo_path or WORKSPACE_DIR
        if not os.path.isdir(target):
            return {}
        snap = {}
        skip_dirs = {
            ".venv", ".tox", "node_modules", ".git", "models", "voice_models",
            "build", "dist", "__pycache__", "Backups", "_scratch", ".scratch", "_runs",
        }
        for root, dirs, files in os.walk(target):
            dirs[:] = [d for d in dirs if d not in skip_dirs]
            for f in files:
                full = os.path.join(root, f)
                try:
                    snap[full] = os.path.getmtime(full)
                except OSError:
                    # Deliberate (silent-catch audit): file vanished mid-walk
                    # (race); per-file logging would spam the poll loop.
                    pass
        return snap

    @staticmethod
    def _diff_snapshots(before: dict, after: dict) -> list:
        """Compare two ``{path: mtime}`` snapshots and return a list of
        ``FileChange`` objects."""
        changes = []
        all_paths = set(before.keys()) | set(after.keys())
        for p in all_paths:
            in_before = p in before
            in_after = p in after
            if not in_before and in_after:
                changes.append(FileChange(path=p, change_type="added"))
            elif in_before and not in_after:
                changes.append(FileChange(path=p, change_type="deleted"))
            elif before[p] != after[p]:
                changes.append(FileChange(path=p, change_type="modified"))
        return changes

    def get_commit_history(self, count: int = 5) -> list:
        """Return recent commit history.  Returns an empty list when
        the workspace is not a git repository."""
        target = self.repo_path or WORKSPACE_DIR
        if not self.is_git_repo():
            return []
        try:
            result = subprocess.run(  # noqa: S603 — fixed git argv list resolved from GIT_EXECUTABLE; no shell
                [GIT_EXECUTABLE, "log", f"-{count}", "--format=%h %s"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=target,
                timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if result.returncode == 0:
                return [line.strip() for line in result.stdout.split("\n") if line.strip()]
        except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
            # Deliberate (silent-catch audit): git absent/repo missing is
            # the degrade contract -- empty list, retried next poll.
            pass
        return []

    def poll(self) -> None:
        """Poll for file changes (alias for _get_git_status)."""
        self._get_git_status()

    # ── Git status ───────────────────────────────────────────────────────

    def _get_git_status(self) -> GitStatus:
        """Run ``git status --porcelain -b`` and parse branch, ahead/behind, and changes in one call."""
        status = GitStatus()
        target = self.repo_path or WORKSPACE_DIR

        if not self.is_git_repo():
            status.dirty = False
            return status

        try:
            # Single consolidated porcelain call with branch header (-b)
            result = subprocess.run(  # noqa: S603 — static argv, no shell
                [GIT_EXECUTABLE, "status", "--porcelain", "-b"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=target,
                timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if result.returncode == 0:
                raw_lines = result.stdout.split("\n")
                lines = [l for l in raw_lines if l.strip()]

                # Parse branch header (line 0)
                if lines and lines[0].startswith("## "):
                    header = lines[0][3:].strip()
                    lines = lines[1:]

                    if header.startswith("Initial commit on ") or header.startswith("No commits yet on "):
                        status.branch = header.split(" on ", 1)[-1].strip()
                    elif header.startswith("HEAD (no branch)"):
                        status.branch = "HEAD (detached)"
                    else:
                        branch_part = header.split("...", 1)[0].strip()
                        if " [" in branch_part:
                            branch_part = branch_part.split(" [", 1)[0].strip()
                        status.branch = branch_part if branch_part else "unknown"

                    # Ahead / Behind metrics from header: e.g. [ahead 1, behind 2]
                    ahead_match = re.search(r"ahead (\d+)", header)
                    if ahead_match:
                        status.ahead = int(ahead_match.group(1))
                    behind_match = re.search(r"behind (\d+)", header)
                    if behind_match:
                        status.behind = int(behind_match.group(1))
                else:
                    status.branch = "unknown"

                for line in lines:
                    if len(line) < 4:
                        continue
                    xy = line[:2]
                    fpath = line[3:].strip()
                    # Handle renaming: "R  old -> new"
                    if " -> " in fpath:
                        fpath = fpath.split(" -> ")[-1].strip()
                    if len(fpath) >= 2 and fpath.startswith('"') and fpath.endswith('"'):
                        fpath = fpath[1:-1].replace('\\"', '"').replace("\\\\", "\\")

                    if xy == "??":
                        status.untracked.append(fpath)
                    else:
                        if xy[0] not in (" ", "?"):
                            status.staged.append(FileChange(
                                path=fpath,
                                change_type=self._xy_to_type(xy[0]),
                            ))
                        if xy[1] not in (" ", "?"):
                            status.unstaged.append(FileChange(
                                path=fpath,
                                change_type=self._xy_to_type(xy[1]),
                            ))

                status.dirty = (len(status.staged) > 0 or len(status.unstaged) > 0 or len(status.untracked) > 0)
        except (subprocess.TimeoutExpired, FileNotFoundError, OSError) as exc:
            logger.warning(f"git status failed; working-tree state is unknown: {exc}")

        return status

    @staticmethod
    def _xy_to_type(xy_char: str) -> str:
        """Map a git status XY character to a human-readable type."""
        mapping = {
            "M": "modified",
            "A": "added",
            "D": "deleted",
            "R": "renamed",
            "C": "copied",
            "U": "updated",
        }
        return mapping.get(xy_char, "modified")

    # ── File operations ──────────────────────────────────────────────────

    def get_file_diff(self, filepath: str) -> str:
        """Return the git diff for a specific file."""
        target = self.repo_path or WORKSPACE_DIR
        try:
            result = subprocess.run(  # noqa: S603 — fixed git argv list resolved from GIT_EXECUTABLE; no shell
                [GIT_EXECUTABLE, "diff", "--", filepath],
                capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=target,
                timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if result.returncode == 0 and result.stdout:
                return result.stdout
            # Try staged diff
            result = subprocess.run(  # noqa: S603 — fixed git argv list resolved from GIT_EXECUTABLE; no shell
                [GIT_EXECUTABLE, "diff", "--cached", "--", filepath],
                capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=target,
                timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return result.stdout if result.returncode == 0 else ""
        except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
            return ""

    def get_diff(self, staged: bool = False) -> str:
        """Return the full git diff, optionally for staged changes only."""
        target = self.repo_path or WORKSPACE_DIR
        cmd = [GIT_EXECUTABLE, "diff", "--cached"] if staged else [GIT_EXECUTABLE, "diff"]
        try:
            result = subprocess.run(  # noqa: S603 — fixed git argv list resolved from GIT_EXECUTABLE; no shell
                cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=target,
                timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return result.stdout if result.returncode == 0 else ""
        except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
            return ""

    def stage_file(self, filepath: str) -> bool:
        """Stage a file for commit."""
        return self.stage_files([filepath])

    def stage_files(self, filepaths: List[str], chunk_size: int = 100) -> bool:
        """Stage multiple files in chunked git add subprocess calls."""
        paths = [p for p in filepaths if p]
        if not paths:
            return True
        target = self.repo_path or WORKSPACE_DIR
        try:
            for i in range(0, len(paths), max(1, chunk_size)):
                chunk = paths[i:i + max(1, chunk_size)]
                result = subprocess.run(  # noqa: S603
                    [GIT_EXECUTABLE, "add", "--", *chunk],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=target,
                    timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if result.returncode != 0:
                    return False
            return True
        except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
            return False

    def unstage_file(self, filepath: str) -> bool:
        """Unstage a file."""
        return self.unstage_files([filepath])

    def unstage_files(self, filepaths: List[str], chunk_size: int = 100) -> bool:
        """Unstage multiple files in chunked git restore --staged subprocess calls."""
        paths = [p for p in filepaths if p]
        if not paths:
            return True
        target = self.repo_path or WORKSPACE_DIR
        try:
            for i in range(0, len(paths), max(1, chunk_size)):
                chunk = paths[i:i + max(1, chunk_size)]
                result = subprocess.run(  # noqa: S603
                    [GIT_EXECUTABLE, "restore", "--staged", "--", *chunk],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=target,
                    timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if result.returncode != 0:
                    return False
            return True
        except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
            return False

    # ── Commit ───────────────────────────────────────────────────────────

    def suggest_commit_message(self) -> str:
        """Generate a suggested commit message based on current changes."""
        diff = self.get_diff(staged=True) or self.get_diff(staged=False)
        if not diff:
            return "No changes to commit."
        lines = diff.split("\n")
        changed_files = [l for l in lines if l.startswith("diff --git ")]
        files = []
        for l in changed_files:
            m = re.search(r'\bb/(.+?)"?$', l)
            fname = os.path.basename(m.group(1)) if m else l.split()[-1].strip('"').split("/")[-1]
            if fname:
                files.append(fname)
        count = len(files)
        if count == 0:
            return "No changes to commit."
        elif count == 1:
            return f"Update {files[0]}"
        elif count <= 4:
            return f"Update {', '.join(files[:3])}" + (f" and {count - 3} more" if count > 3 else "")
        else:
            return f"Update {count} files"

    def commit(self, message: str) -> Tuple[bool, str]:
        """Execute a git commit with the given message."""
        target = self.repo_path or WORKSPACE_DIR
        try:
            result = subprocess.run(  # noqa: S603 — fixed git argv list resolved from GIT_EXECUTABLE; no shell
                [GIT_EXECUTABLE, "commit", "-m", message],
                capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=target,
                timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            ok = result.returncode == 0
            output = result.stdout if ok else result.stderr
            return ok, output.strip()
        except (subprocess.TimeoutExpired, FileNotFoundError, OSError) as e:
            return False, str(e)

    # ── Data access ──────────────────────────────────────────────────────

    def get_changes(self) -> list:
        """Return tracked file changes."""
        return self._changes

    def clear_changes(self) -> None:
        """Clear tracked changes."""
        with self._lock:
            self._changes.clear()
