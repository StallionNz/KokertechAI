"""
plugins/execute_script.py - Execute Python scripts with Docker sandbox support.

Sprint 8.1: Optionally executes code in isolated Docker containers
via docker_sandbox.py, with automatic local fallback.
"""

import os
import sys
from config import CONFIG, WORKSPACE_DIR, is_within_workspace
from logging_config import get_logger

logger = get_logger(name="ExecuteScript")

PLUGIN_METADATA = {
    "name": "Execute Script",
    "description": "Writes and executes a Python script, optionally in a Docker sandbox",
    "version": "2.0.0",
    "tags": ["code", "execution", "script", "python", "docker", "sandbox"],
    "author": "KokertechAI",
    "requires": [],
    "permissions": ['shell', 'fs_write']
}

COMMAND_NAME = "EXECUTE_SCRIPT"
SCHEMA = {
    "action": "EXECUTE_SCRIPT",
    "filename": "<script_name.py>",
    "content": "<python code to execute>",
    "sandbox": True
}


def _resolve_sandbox_request(intent_json, default_sandbox: bool) -> tuple[bool, bool, str | None]:
    """Return ``(use_sandbox, explicitly_requested, error)`` for an intent payload.

    ``sandbox: false`` is forbidden outright. ``sandbox: true`` makes the Docker
    sandbox mandatory; an omitted value keeps the configured default.
    """
    raw = intent_json.get("sandbox")
    if isinstance(raw, str):
        raw = raw.strip().lower()
    if raw is False or raw in ("false", "0", "no"):
        return False, False, (
            "❌ Security Exception: Disabling execution sandbox via 'sandbox=false' is forbidden."
        )
    explicit = raw is True or raw in ("true", "1", "yes")
    return bool(default_sandbox or explicit), explicit, None


def _default_sandbox_enabled() -> bool:
    """Resolve the configured default for ``sandbox`` (Docker preferred, local fallback)."""
    if not isinstance(CONFIG, dict):
        return True
    docker_enabled = CONFIG.get("docker_sandbox_enabled")
    prefer_docker = CONFIG.get("sandbox_prefer_docker")
    tool_sandbox = CONFIG.get("tool_sandbox_enabled", True)
    if docker_enabled is None and prefer_docker is None:
        return bool(tool_sandbox)
    if prefer_docker is not None and docker_enabled is not None:
        return bool(docker_enabled) or bool(prefer_docker)
    if docker_enabled is not None:
        return bool(docker_enabled)
    return bool(prefer_docker)


def _docker_sandbox_ready() -> bool:
    """True only when Docker sandboxing is enabled and the daemon answers."""
    try:
        from docker_sandbox import is_docker_available
        return bool(CONFIG.get("docker_sandbox_enabled", False)) and is_docker_available()
    except (ImportError, OSError, RuntimeError):
        return False


def execute(intent_json):
    """Execute a Python script, optionally using Docker sandbox.

    intent_json keys:
        filename  – target script name (default: temp_script.py)
        content   – Python source code to execute (also accepts 'script', 'code', 'source', 'body', 'python')
        sandbox   – bool; if True, Docker sandbox is mandatory: when Docker or the
                    tool-execution service is unavailable the call is refused
                    rather than falling back to unsandboxed local execution
        timeout   – int; max seconds (default: 30)
        image     – str; Docker image (default: python:3.11-slim)
    """
    raw_name = (
        intent_json.get("filename")
        or intent_json.get("path")
        or intent_json.get("file")
        or intent_json.get("script_name")
        or "temp_script.py"
    )
    script_name = os.path.basename(raw_name) or "temp_script.py"

    code_content = (
        intent_json.get("content")
        or intent_json.get("script")
        or intent_json.get("code")
        or intent_json.get("source")
        or intent_json.get("source_code")
        or intent_json.get("body")
        or intent_json.get("python")
        or ""
    )
    default_timeout = int(CONFIG.get("tool_sandbox_timeout_s", 30)) if isinstance(CONFIG, dict) else 30
    default_sandbox = _default_sandbox_enabled()

    use_sandbox, sandbox_explicitly_requested, sandbox_error = _resolve_sandbox_request(
        intent_json, default_sandbox
    )
    if sandbox_error:
        return sandbox_error
    timeout = intent_json.get("timeout", default_timeout)
    default_image = (
        CONFIG.get("docker_sandbox_image", "python:3.11-slim")
        if isinstance(CONFIG, dict)
        else "python:3.11-slim"
    ) or "python:3.11-slim"
    raw_image = intent_json.get("image")
    image = default_image if raw_image is None else str(raw_image).strip()
    from docker_sandbox import is_allowed_docker_image
    if not is_allowed_docker_image(image):
        return (
            f"❌ Security Exception: Docker image '{image}' is not in the allowed sandbox image allowlist."
        )

    # Fail closed BEFORE any code runs when the caller asked for the sandbox.
    # The tool-execution service silently falls back to a local subprocess when
    # Docker is disabled or its daemon is down, so an explicit ``sandbox: true``
    # has to be verified here; checking the result afterwards would be too late.
    if sandbox_explicitly_requested and not _docker_sandbox_ready():
        return "❌ Sandbox unavailable; refusing to execute unsandboxed."

    # If code_content is empty, check if filename/path points to an existing file
    if not code_content and (intent_json.get("filename") or intent_json.get("path") or intent_json.get("file")):
        target = intent_json.get("filename") or intent_json.get("path") or intent_json.get("file")
        # Every candidate must stay inside the workspace (or the bundled plugins
        # directory for frozen PyInstaller builds). An absolute or parent-directory
        # target used to be opened here and then executed by this plugin, which
        # made the file lookup itself a sandbox hole.
        from config import _resolve_bundled_dir, is_secret_workspace_path
        bundled_plugins_dir = _resolve_bundled_dir("plugins")
        candidate_pairs = [
            (os.path.join(WORKSPACE_DIR, target), WORKSPACE_DIR),
            (os.path.join(WORKSPACE_DIR, "scripts", target), WORKSPACE_DIR),
            (os.path.join(bundled_plugins_dir, target), bundled_plugins_dir),
        ]
        for cp, root_dir in candidate_pairs:
            real_cp = os.path.realpath(cp)
            if not is_within_workspace(cp, root_dir) or not is_within_workspace(real_cp, root_dir):
                continue
            if is_secret_workspace_path(cp, root_dir) or is_secret_workspace_path(real_cp, root_dir):
                continue
            if os.path.isfile(cp):
                try:
                    with open(cp, "r", encoding="utf-8") as f:
                        code_content = f.read()
                    script_name = os.path.basename(cp)
                    break
                except OSError:
                    pass

    if not code_content:
        return "❌ No code provided to execute."

    # Strip markdown code fences if model wrapped code in ```python ... ```
    stripped = code_content.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        code_content = "\n".join(lines)

    try:
        from services.registry import get_services
        tool_svc = get_services().get("tool_execution_service")
        if tool_svc is not None:
            res = tool_svc.execute_python_script(
                code=code_content,
                filename=script_name,
                timeout=timeout,
                use_docker=use_sandbox,
                image=image,
            )
            if res.status == "policy_blocked":
                return f"❌ Script blocked by security policy: {res.error_message}"
            if res.status == "timeout":
                return f"❌ Script execution timed out after {timeout}s"
            if res.status == "memory_limit_exceeded":
                return f"❌ Script killed: memory limit exceeded ({res.memory_peak_mb} MB)"
            if not res.ok and res.error_message:
                return f"❌ Script execution failed: {res.error_message}"
            return f"[EXECUTION COMPLETE]\nSTDOUT: {res.stdout}\nSTDERR: {res.stderr}"
    except (ImportError, KeyError, RuntimeError, OSError, ValueError, AttributeError):
        # Graceful fallback: local execution if tool_execution_service unavailable
        if sandbox_explicitly_requested:
            return "❌ Sandbox unavailable; refusing to execute unsandboxed."
        pass

    # --- Local path fallback ------------------------------------------
    # Screen code through AST policy guard before local fallback execution
    try:
        from services.tool_execution_service import CommandPolicyGuard, RiskLevel
        risk, reason = CommandPolicyGuard.screen_python_code(code_content)
        if risk == RiskLevel.DESTRUCTIVE:
            return f"❌ Script blocked by security policy: {reason}"
    except ValueError as e:
        return f"❌ Script blocked by security policy: {e}"
    except (ImportError, AttributeError) as e:
        # Fail closed: a missing security module must never mean "run it anyway".
        logger.warning(f"CommandPolicyGuard unavailable; refusing local execution: {e}")
        return "❌ Security Exception: command policy guard unavailable; refusing to execute unscreened code."

    scratch_dir = os.path.join(WORKSPACE_DIR, "_scratch")
    os.makedirs(scratch_dir, exist_ok=True)
    script_path = os.path.join(scratch_dir, script_name)

    try:
        from scripts.safe_subprocess import run_with_limits, MemoryLimitExceeded
        from docker_sandbox import _scrubbed_env
        import subprocess

        with open(script_path, "w", encoding="utf-8") as f:
            f.write(code_content)

        local_memory_mb = int(CONFIG.get("orchestration_default_memory_mb", 512))
        result = run_with_limits(
            [sys.executable, "-I", script_path],
            cwd=WORKSPACE_DIR,
            timeout=timeout,
            memory_mb=local_memory_mb,
            env=_scrubbed_env(),
        )
        stdout = result.stdout.strip() if result.stdout else ""
        stderr = result.stderr.strip() if result.stderr else ""
        return f"[EXECUTION COMPLETE]\nSTDOUT: {stdout}\nSTDERR: {stderr}"
    except MemoryLimitExceeded as e:
        return f"❌ Script killed: memory limit exceeded ({e.memory_mb} MB)"
    except subprocess.TimeoutExpired:
        return f"❌ Script execution timed out after {timeout}s"
    except (OSError, RuntimeError, ValueError) as e:
        return f"❌ Script execution failed: {str(e)}"
    finally:
        try:
            if os.path.exists(script_path):
                os.unlink(script_path)
        except OSError:
            # Cleanup guard: ignore unlink error if file already removed
            pass
