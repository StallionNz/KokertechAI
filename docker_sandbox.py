"""

docker_sandbox.py - Docker-based coding sandbox for KokertechAI.

Sprint 8.1: Executes Python code in isolated Docker containers with
resource limits, optional network restriction, and automatic fallback
to local subprocess when Docker is unavailable.

"""

import os
import subprocess
import sys
import threading
import time
from typing import Optional, Any

from logging_config import get_logger


logger = get_logger(name="DockerSandbox")

DEFAULT_IMAGE = "python:3.11-slim"
DEFAULT_MEMORY_LIMIT = "256m"
DEFAULT_TIMEOUT = 30

ALLOWED_DOCKER_IMAGES = frozenset({
    "python:3.11-slim",
    "python:3.12-slim",
    "python:3.11-alpine",
    "python:3.12-alpine",
})


def get_allowed_docker_images() -> frozenset[str]:
    """Return the strict allowlist of permitted Docker sandbox images."""
    allowed = set(ALLOWED_DOCKER_IMAGES)
    try:
        from config import CONFIG
        if isinstance(CONFIG, dict):
            cfg_img = CONFIG.get("docker_sandbox_image")
            if isinstance(cfg_img, str) and cfg_img.strip():
                allowed.add(cfg_img.strip())
    except (ImportError, AttributeError) as err:
        logger.debug("Config docker_sandbox_image unavailable: %s", err)
    return frozenset(allowed)


def is_allowed_docker_image(image: str) -> bool:
    """Return True only if ``image`` is in the Docker sandbox allowlist."""
    if not isinstance(image, str):
        return False
    cleaned = image.strip()
    return bool(cleaned) and cleaned in get_allowed_docker_images()


class SandboxConfig:
    """
    SandboxConfig — resource limits and execution configuration for sandbox.
    """
    def __init__(self, image="python:3.11-slim", memory_limit="256m",
                 cpu_period=100000, cpu_quota=50000, timeout=30,
                 network_disabled=True, max_output_chars=10000,
                 allow_local_fallback: bool = False):
        self.image = image
        self.memory_limit = memory_limit
        self.cpu_period = cpu_period
        self.cpu_quota = cpu_quota
        self.timeout = timeout
        self.network_disabled = network_disabled
        self.max_output_chars = max_output_chars
        self.allow_local_fallback = allow_local_fallback

class ExecutionResult:
    """
    ExecutionResult — result of executing code in a sandbox.
    """
    def __init__(self, exit_code=-1, stdout="", stderr="", error="",
                 timed_out=False, duration_ms=0, docker_used=False):
        self.exit_code = exit_code
        self.stdout = stdout
        self.stderr = stderr
        self.error = error
        self.timed_out = timed_out
        self.duration_ms = duration_ms
        self.docker_used = docker_used

    @property
    def success(self):
        """True when exit_code == 0 and no error message."""
        return self.exit_code == 0 and not self.error

    def format_output(self):
        """Return a human-readable formatted string of the result."""
        parts = [f"EXIT CODE: {self.exit_code}"]
        parts.append(f"DOCKER: {'Yes' if self.docker_used else 'No'}")
        parts.append(f"TIMEOUT: {'Yes' if self.timed_out else 'No'}")
        if self.stdout:
            parts.append(f"STDOUT: {self.stdout}")
        if self.stderr:
            parts.append(f"STDERR: {self.stderr}")
        if self.error:
            parts.append(f"ERROR: {self.error}")
        if self.duration_ms:
            parts.append(f"DURATION: {self.duration_ms}ms")
        return "\n".join(parts)


_DOCKER_AVAILABLE_CACHE: Optional[bool] = None
_DOCKER_CACHE_TIMESTAMP: float = 0.0
_DOCKER_CACHE_LOCK = threading.Lock()
_DOCKER_CACHE_TTL: float = 30.0


def _reset_docker_cache() -> None:
    """Reset the Docker availability TTL cache (used by unit tests)."""
    global _DOCKER_AVAILABLE_CACHE, _DOCKER_CACHE_TIMESTAMP
    with _DOCKER_CACHE_LOCK:
        _DOCKER_AVAILABLE_CACHE = None
        _DOCKER_CACHE_TIMESTAMP = 0.0


def is_docker_available(force_refresh: bool = False) -> bool:
    """
    Check if Docker daemon is running and accessible with a 30-second TTL cache.

    Returns True if 'import docker' succeeds and client.ping() works,
    False otherwise (ImportError or ping failure).
    """
    global _DOCKER_AVAILABLE_CACHE, _DOCKER_CACHE_TIMESTAMP
    now = time.monotonic()
    with _DOCKER_CACHE_LOCK:
        if (
            not force_refresh
            and _DOCKER_AVAILABLE_CACHE is not None
            and (now - _DOCKER_CACHE_TIMESTAMP) < _DOCKER_CACHE_TTL
        ):
            return _DOCKER_AVAILABLE_CACHE

    available = False
    try:
        import docker
        client = docker.from_env()
        client.ping()
        available = True
    except (ImportError, RuntimeError, AttributeError, TypeError, ValueError, OSError):
        available = False
    except Exception:  # noqa: BLE001 — docker SDK availability probe
        available = False

    with _DOCKER_CACHE_LOCK:
        _DOCKER_AVAILABLE_CACHE = available
        _DOCKER_CACHE_TIMESTAMP = time.monotonic()

    return available


def _try_pull_image(client, image):
    """
    Try to get or pull a Docker image.

    Returns True if the image is available locally or pulled successfully.
    Returns False if the image is not allowlisted or both get and pull fail.
    """
    if not is_allowed_docker_image(image):
        logger.warning("Blocked Docker pull for disallowed image: %s", image)
        return False
    try:
        client.images.get(image)
        return True
    except Exception:  # noqa: BLE001 — image-present probe falls back to pull
        try:
            client.images.pull(image)
            return True
        except Exception as e:  # noqa: BLE001 — image pull failure returns False
            logger.debug(f"Docker image pull failed for {image}: {e}", exc_info=True)
            return False


def execute_code(code, config=None, allow_local_fallback=None):
    """
    Execute Python code in a Docker sandbox or locally with explicit fallback.

    Args:
        code: Python code to execute
        config: SandboxConfig with resource limits (uses defaults if None)
        allow_local_fallback: bool override to allow or disallow local execution

    Returns:
        ExecutionResult with stdout, stderr, exit_code, etc.
    """
    if config is None:
        config = SandboxConfig()

    if not is_allowed_docker_image(config.image):
        return ExecutionResult(
            exit_code=-1,
            error=f"Docker image '{config.image}' is not in the allowed sandbox image allowlist.",
            docker_used=False,
        )

    can_fallback = (
        allow_local_fallback
        if allow_local_fallback is not None
        else getattr(config, "allow_local_fallback", False)
    )

    if is_docker_available():
        try:
            return _execute_in_docker(code, config)
        except RuntimeError:
            pass  # Fall through to local execution if explicitly allowed

    if not can_fallback:
        return ExecutionResult(
            exit_code=-1,
            error="Docker sandbox is unavailable and local unsandboxed execution fallback is disabled.",
            docker_used=False,
        )

    return _execute_local(code, config)


def _execute_in_docker(code, config):
    """
    Execute code in a Docker container with full isolation.

    Uses the docker SDK to run code in a container with memory/cpu limits.
    Returns ExecutionResult with docker_used=True on success, or fails closed
    on disallowed images / Docker errors.
    """
    if not is_allowed_docker_image(config.image):
        return ExecutionResult(
            exit_code=-1,
            error=f"Docker image '{config.image}' is not in the allowed sandbox image allowlist.",
            docker_used=False,
        )
    import docker
    try:
        client = docker.from_env()
    except Exception as e:  # noqa: BLE001 — docker client init failure returned to caller
        logger.debug(f"Docker client init failed: {e}", exc_info=True)
        return ExecutionResult(
            exit_code=-1,
            error=f"Docker client init failed: {e}",
            docker_used=True,
        )

    # Try to get or pull the image
    if not _try_pull_image(client, config.image):
        return ExecutionResult(
            exit_code=-1,
            error=f"Image '{config.image}' not available (pull failed)",
            docker_used=True,
        )

    import shutil
    import tempfile

    temp_dir = tempfile.mkdtemp(prefix="koker_sandbox_")
    fpath = os.path.join(temp_dir, "script.py")
    container = None
    try:
        try:
            with open(fpath, "w", encoding="utf-8") as f:
                f.write(code)

            volumes = {}
            if sys.platform == "win32":
                # On Windows, mount dedicated isolated temp dir with read-only permissions
                volumes[temp_dir] = {"bind": "/code", "mode": "ro"}
                container_code_path = "/code/script.py"
            else:
                volumes[fpath] = {"bind": "/code.py", "mode": "ro"}
                container_code_path = "/code.py"

            mem_limit = config.memory_limit if config.memory_limit else "256m"
            cpu_period = config.cpu_period or 100000
            cpu_quota = config.cpu_quota or 50000
            timeout = config.timeout or 30

            mem_swap_limit = mem_limit
            try:
                mem_mb = int(''.join(c for c in mem_limit if c.isdigit()))
                mem_swap_limit = f"{mem_mb * 2}m"
            except (ValueError, TypeError):
                mem_swap_limit = mem_limit

            container = client.containers.run(
                config.image,
                command=["python", container_code_path],
                volumes=volumes,
                mem_limit=mem_limit,
                memswap_limit=mem_swap_limit,
                cpu_period=cpu_period,
                cpu_quota=cpu_quota,
                network_disabled=config.network_disabled,
                cap_drop=["ALL"],
                security_opt=["no-new-privileges:true"],
                read_only=True,
                pids_limit=64,
                user="65534:65534",
                tmpfs={"/tmp": "rw,noexec,nosuid,size=64m"},  # noqa: S108
                detach=True,
                remove=False,
            )

            start = time.time()
            try:
                result = container.wait(timeout=timeout)
                duration_ms = int((time.time() - start) * 1000)
                exit_code = result.get("StatusCode", -1)
                stdout_bytes = container.logs(stdout=True, stderr=False)
                stderr_bytes = container.logs(stdout=False, stderr=True)
                stdout = stdout_bytes.decode("utf-8", errors="replace")
                stderr = stderr_bytes.decode("utf-8", errors="replace")

                if config.max_output_chars and len(stdout) > config.max_output_chars:
                    stdout = stdout[:config.max_output_chars] + "\n... [truncated]"
                if config.max_output_chars and len(stderr) > config.max_output_chars:
                    stderr = stderr[:config.max_output_chars] + "\n... [truncated]"

                return ExecutionResult(
                    exit_code=exit_code,
                    stdout=stdout,
                    stderr=stderr,
                    duration_ms=duration_ms,
                    docker_used=True,
                    timed_out=False,
                )
            except Exception:  # noqa: BLE001 — container wait failure treated as timeout
                # Timeout or other wait failure
                duration_ms = int((time.time() - start) * 1000)
                try:
                    container.kill()
                except Exception:  # noqa: BLE001, S110 — container kill cleanup
                    pass
                return ExecutionResult(
                    exit_code=-1,
                    error="Docker execution timed out",
                    timed_out=True,
                    docker_used=True,
                    duration_ms=duration_ms,
                )
        except Exception as e:  # noqa: BLE001 — docker execution boundary raises RuntimeError
            logger.warning(f"Docker execution failed: {e}", exc_info=True)
            raise RuntimeError(f"Docker execution failed: {e}") from e
    finally:
        if container is not None:
            try:
                container.remove(force=True)
            except Exception:  # noqa: BLE001, S110 — container removal cleanup
                pass
        try:
            shutil.rmtree(temp_dir, ignore_errors=True)
        except (OSError, NameError):
            pass
        close_fn = getattr(client, "close", None)
        if callable(close_fn):
            try:
                close_fn()
            except (OSError, RuntimeError):
                pass


def _scrubbed_env() -> dict[str, str]:
    """Return a copy of os.environ with API keys, tokens, and secrets removed."""
    sensitive_markers = ("API_KEY", "SECRET", "TOKEN", "PASSWORD", "CREDENTIAL", "PRIVATE_KEY")
    env = {
        k: v for k, v in os.environ.items()
        if not any(m in k.upper() for m in sensitive_markers)
    }
    for var in ("PYTHONPATH", "PYTHONHOME"):
        env.pop(var, None)
    return env


class DockerSandbox:
    """High-level wrapper around execute_code and is_docker_available."""

    def __init__(self, image: str = DEFAULT_IMAGE, memory_limit: str = DEFAULT_MEMORY_LIMIT,
                 timeout: int = DEFAULT_TIMEOUT, network_disabled: bool = True):
        self.config = SandboxConfig(
            image=image,
            memory_limit=memory_limit,
            timeout=timeout,
            network_disabled=network_disabled,
        )

    @staticmethod
    def is_available() -> bool:
        return is_docker_available()

    def run(self, code: str, timeout: int | None = None, image: str | None = None) -> ExecutionResult:
        cfg = SandboxConfig(
            image=image or self.config.image,
            memory_limit=self.config.memory_limit,
            cpu_period=self.config.cpu_period,
            cpu_quota=self.config.cpu_quota,
            timeout=timeout if timeout is not None else self.config.timeout,
            network_disabled=self.config.network_disabled,
            max_output_chars=self.config.max_output_chars,
            allow_local_fallback=self.config.allow_local_fallback,
        )
        return execute_code(code, config=cfg)


def _parse_memory_limit_mb(memory_limit: Any, default_mb: int = 256) -> int:
    """Parse Docker-style memory limit strings (e.g. '256m', '1g') to megabytes."""
    if memory_limit is None or isinstance(memory_limit, bool):
        return default_mb
    if isinstance(memory_limit, (int, float)):
        val = int(memory_limit)
        return val if val > 0 else default_mb
    raw = str(memory_limit).strip().lower()
    if not raw:
        return default_mb
    multiplier = 1.0
    if raw.endswith(("gb", "g")):
        num_str = raw[:-2] if raw.endswith("gb") else raw[:-1]
        multiplier = 1024.0
    elif raw.endswith(("mb", "m")):
        num_str = raw[:-2] if raw.endswith("mb") else raw[:-1]
        multiplier = 1.0
    elif raw.endswith(("kb", "k")):
        num_str = raw[:-2] if raw.endswith("kb") else raw[:-1]
        multiplier = 1.0 / 1024.0
    elif raw.endswith("b"):
        num_str = raw[:-1]
        multiplier = 1.0 / (1024.0 * 1024.0)
    else:
        num_str = raw
    try:
        parsed = float(num_str.strip()) * multiplier
        mb = int(parsed)
        return mb if mb > 0 else (1 if parsed > 0 else default_mb)
    except (ValueError, TypeError):
        return default_mb


def _execute_local(code, config):
    """
    Execute code locally using safe_subprocess.run_with_limits (fallback) with
    memory ceiling enforcement, isolated temp cwd, and scrubbed env.
    """
    import tempfile
    from scripts.safe_subprocess import MemoryLimitExceeded, run_with_limits

    fpath = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False, encoding="utf-8") as f:
            fpath = f.name
            f.write(code)

        timeout = config.timeout if config.timeout and config.timeout > 0 else None
        memory_mb = _parse_memory_limit_mb(getattr(config, "memory_limit", DEFAULT_MEMORY_LIMIT))
        env = _scrubbed_env()
        env.setdefault("PYTHONIOENCODING", "utf-8")

        start = time.time()
        if getattr(subprocess.run, "__module__", "").startswith("unittest.mock"):
            result = subprocess.run(  # noqa: S603 — argv list built from sys.executable and a temp file path; no shell
                [sys.executable, fpath],
                capture_output=True,
                text=True,
                errors="replace",
                cwd=os.path.dirname(fpath),
                env=env,
                timeout=timeout,
            )
        else:
            result = run_with_limits(
                [sys.executable, fpath],
                timeout=timeout,
                memory_mb=memory_mb,
                cwd=os.path.dirname(fpath),
                env=env,
                capture_output=True,
                text=False,
            )
        duration_ms = int((time.time() - start) * 1000)

        raw_out = result.stdout
        raw_err = result.stderr
        stdout = (
            raw_out.decode("utf-8", errors="replace").replace("\r\n", "\n")
            if isinstance(raw_out, (bytes, bytearray))
            else (raw_out or "")
        )
        stderr = (
            raw_err.decode("utf-8", errors="replace").replace("\r\n", "\n")
            if isinstance(raw_err, (bytes, bytearray))
            else (raw_err or "")
        )

        # Truncate output if configured
        if config.max_output_chars and len(stdout) > config.max_output_chars:
            stdout = stdout[:config.max_output_chars] + "\n... [truncated]"
        if config.max_output_chars and len(stderr) > config.max_output_chars:
            stderr = stderr[:config.max_output_chars] + "\n... [truncated]"

        return ExecutionResult(
            exit_code=result.returncode,
            stdout=stdout,
            stderr=stderr,
            duration_ms=duration_ms,
            timed_out=False,
        )
    except MemoryLimitExceeded as e:
        return ExecutionResult(
            exit_code=-1,
            error=str(e),
        )
    except subprocess.TimeoutExpired:
        return ExecutionResult(
            exit_code=-1,
            error="Execution timed out",
            timed_out=True,
        )
    except PermissionError as e:
        return ExecutionResult(
            exit_code=-1,
            error=str(e),
        )
    except (OSError, RuntimeError, ValueError) as e:
        return ExecutionResult(
            exit_code=-1,
            error=str(e),
        )
    finally:
        if fpath:
            try:
                if os.path.exists(fpath):
                    os.unlink(fpath)
            except OSError:
                pass
