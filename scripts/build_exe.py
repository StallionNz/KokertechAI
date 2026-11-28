#!/usr/bin/env python3
"""
build_exe.py — PyInstaller packaging helper for KokertechAI.

Builds a standalone Windows executable for KokertechAI into dist/KokertechAI
(or dist/KokertechAI.exe with --onefile) and verifies the resulting bundle.

Usage:
    python scripts/build_exe.py
    python scripts/build_exe.py --onefile
    python scripts/build_exe.py --smoke-test
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Tuple

WORKSPACE_DIR = os.environ.get(
    "KOKERTECH_WORKSPACE_DIR",
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
)

BUNDLE_DATA_FOLDERS: tuple[str, ...] = (
    "assets",
    "plugins",
    "vault",
    "services",
    "tabs",
    "cli",
    "subagents",
    "agent",
    "static",
    "templates",
)

STAGE_EXCLUSIONS: tuple[str, ...] = (
    "__pycache__",
    "*.pyc",
    "*.pyo",
    "repo_graph_*",
    "dashboard_preview.png",
)

CORE_HIDDEN_IMPORTS: tuple[str, ...] = (
    "PyQt6",
    "PyQt6.QtCore",
    "PyQt6.QtGui",
    "PyQt6.QtWidgets",
    "PyQt6.QtWebEngineCore",
    "PyQt6.QtWebEngineWidgets",
    "logging_config",
    "config",
    "ai_base",
    "memory_vault",
    "kokertechController",
    "vault",
    "services",
    "tabs",
    "cli",
    "cli.commands",
    "cli.session",
    "utils",
    "utils.tls_guard",
)

PLUGIN_HIDDEN_IMPORTS: tuple[str, ...] = (
    "bs4",
    "docx",
    "openpyxl",
    "pandas",
    "pypdf",
    "send2trash",
    "joblib",
    "duckduckgo_search",
    "flask",
    "fastapi",
    "uvicorn",
    "starlette",
    "networkx",
    "yaml",
    "PIL",
    "pytesseract",
    "mss",
    "sklearn",
    "tabulate",
    "jinja2",
    "pydantic",
)


def get_project_version(workspace_dir: str = WORKSPACE_DIR) -> Tuple[Tuple[int, int, int, int], str]:
    """Extract current project version from canonical version sources or CHANGELOG.md [EXT-34]."""
    version_str = "0.43.0"
    for candidate in ("version.py", "config.py", "main.py"):
        cand_path = os.path.join(workspace_dir, candidate)
        if os.path.exists(cand_path):
            try:
                with open(cand_path, "r", encoding="utf-8") as f:
                    text = f.read()
                m = re.search(r'__version__\s*=\s*["\']v?(\d+)\.(\d+)\.(\d+)["\']', text)
                if m:
                    version_str = f"{m.group(1)}.{m.group(2)}.{m.group(3)}"
                    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), 0), version_str
            except (OSError, ValueError):
                version_str = "0.43.0"

    changelog = os.path.join(workspace_dir, "CHANGELOG.md")
    if os.path.exists(changelog):
        try:
            with open(changelog, "r", encoding="utf-8") as f:
                for line in f:
                    m = re.search(r"##\s*\[?v?(\d+)\.(\d+)\.(\d+)\]?", line)
                    if m:
                        version_str = f"{m.group(1)}.{m.group(2)}.{m.group(3)}"
                        parts = [int(m.group(1)), int(m.group(2)), int(m.group(3)), 0]
                        return (parts[0], parts[1], parts[2], parts[3]), version_str
        except (OSError, ValueError):
            version_str = "0.43.0"
    return (0, 43, 0, 0), version_str


def create_version_info_file(
    output_path: str,
    version_tuple: Tuple[int, int, int, int] = (0, 43, 0, 0),
    version_str: str = "0.43.0",
    company_name: str = "KokertechAI",
    file_description: str = "KokertechAI Desktop Automation System",
    copyright_str: str = "Copyright (C) 2026 Kokertech Pty Ltd (Jacques de Koker)",
    product_name: str = "KokertechAI",
) -> str:
    """Generate a PyInstaller-compatible Windows version_info.txt resource file [EXT-34]."""
    content = f'''# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers={version_tuple},
    prodvers={version_tuple},
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo(
      [
        StringTable(
          '040904B0',
          [
            StringStruct('CompanyName', '{company_name}'),
            StringStruct('FileDescription', '{file_description}'),
            StringStruct('FileVersion', '{version_str}'),
            StringStruct('InternalName', '{product_name}'),
            StringStruct('LegalCopyright', '{copyright_str}'),
            StringStruct('OriginalFilename', '{product_name}.exe'),
            StringStruct('ProductName', '{product_name}'),
            StringStruct('ProductVersion', '{version_str}')
          ]
        )
      ]
    ),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
'''
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(content)
    return output_path


def _stage_bundle_folder(workspace_dir: str, stage_root: str, folder: str) -> str:
    """Stage a clean copy of ``folder`` excluding caches and dev artifacts."""
    src = os.path.join(workspace_dir, folder)
    if not os.path.isdir(src):
        return src
    dst = os.path.join(stage_root, folder)
    if os.path.exists(dst):
        shutil.rmtree(dst, ignore_errors=True)
    # A re-run over an existing stage root can hit WinError 183 when the prior
    # tree is still locked (AV/indexer); merging lets the build proceed while
    # the exclusion filter keeps the copied payload clean.
    shutil.copytree(
        src, dst, ignore=shutil.ignore_patterns(*STAGE_EXCLUSIONS), dirs_exist_ok=True
    )
    return dst


def _prune_bundle_bloat(dist_dir: str) -> int:
    """Remove build-only SDK artifacts (*.lib, *.h, *.hpp, cmake/) from _internal/."""
    internal_dir = os.path.join(dist_dir, "_internal")
    if not os.path.isdir(internal_dir):
        return 0
    removed = 0
    for root, dirs, files in os.walk(internal_dir, topdown=True):
        for dname in list(dirs):
            if dname.lower() == "cmake":
                shutil.rmtree(os.path.join(root, dname), ignore_errors=True)
                dirs.remove(dname)
                removed += 1
        for fname in files:
            if fname.lower().endswith((".lib", ".h", ".hpp")):
                try:
                    os.remove(os.path.join(root, fname))
                    removed += 1
                except OSError:
                    continue
    return removed


def smoke_test_bundle(dist_dir: str, onefile: bool = False, timeout_s: float = 60.0) -> int:
    """Verify frozen KokertechAI.exe assets and clean headless startup."""
    exe_path = os.path.join(dist_dir, "KokertechAI.exe")
    if not os.path.isfile(exe_path):
        print(f"[!] SMOKE TEST FAILED: executable missing at {exe_path}")
        return 1

    required_files = [
        os.path.join(dist_dir, "models", "README.txt"),
        os.path.join(dist_dir, "LICENSE"),
    ]
    if not onefile:
        internal_dir = os.path.join(dist_dir, "_internal")
        for sub in ("assets", "plugins", "templates", "static"):
            candidate = os.path.join(internal_dir, sub)
            if not os.path.isdir(candidate):
                print(f"[!] SMOKE TEST FAILED: bundled resource dir missing: {candidate}")
                return 1
        for root, _, files in os.walk(dist_dir):
            for fname in files:
                if fname.endswith((".pyc", ".pyo")):
                    print(f"[!] SMOKE TEST FAILED: stray bytecode file in bundle: {os.path.join(root, fname)}")
                    return 1

    for req_file in required_files:
        if not os.path.isfile(req_file):
            print(f"[!] SMOKE TEST FAILED: required distribution file missing: {req_file}")
            return 1

    smoke_ws = tempfile.mkdtemp(prefix="kt_smoke_")
    env = dict(os.environ)
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["KOKERTECH_MOCK_MODE"] = "1"
    env["KOKERTECH_WORKSPACE_DIR"] = smoke_ws
    proc = None
    try:
        proc = subprocess.Popen(  # noqa: S603
            [exe_path, "--smoke-check"],
            cwd=dist_dir,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            # communicate() drains both pipes concurrently: waiting on the
            # process alone deadlocks once llama.cpp's model-load log fills
            # the OS pipe buffer and the child blocks writing to it.
            stdout, stderr = proc.communicate(timeout=timeout_s)
            rc = proc.returncode
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            print(f"[!] SMOKE TEST FAILED: {exe_path} --smoke-check timed out after {timeout_s}s.")
            return 1

        sentinel_seen = "KOKERTECH_SMOKE_OK" in (stdout or "")
        if rc != 0:
            print(f"[!] SMOKE TEST FAILED: {exe_path} exited with code {rc}")
            if stdout:
                print(stdout[-2000:])
            if stderr:
                print(stderr[-2000:])
            return 1
        detail = "KOKERTECH_SMOKE_OK, exit 0" if sentinel_seen else "exit 0"
        print(f"[OK] Frozen executable smoke test passed ({exe_path}, {detail}).")
        return 0
    except OSError as err:
        print(f"[!] SMOKE TEST FAILED: could not launch {exe_path}: {err}")
        return 1
    finally:
        if proc is not None and proc.poll() is None:
            proc.kill()
        shutil.rmtree(smoke_ws, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Package KokertechAI into a Windows executable")
    parser.add_argument("--onefile", action="store_true", help="Package into a single standalone .exe")
    parser.add_argument("--onedir", action="store_true", help="Package into a directory (default)")
    parser.add_argument(
        "--smoke-test",
        action="store_true",
        help="Run frozen-bundle smoke test on existing dist/ output without rebuilding",
    )
    parser.add_argument(
        "--skip-smoke-test",
        action="store_true",
        help="Skip post-build frozen-bundle smoke test",
    )
    args = parser.parse_args()

    is_onefile = bool(args.__dict__.get("onefile"))
    dist_dir = (
        os.path.join(WORKSPACE_DIR, "dist")
        if is_onefile
        else os.path.join(WORKSPACE_DIR, "dist", "KokertechAI")
    )

    if args.__dict__.get("smoke_test"):
        return smoke_test_bundle(dist_dir, onefile=is_onefile)

    # Verify PyInstaller is installed
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        print("[!] ERROR: PyInstaller is not installed in the active environment.")
        print("    Please install it explicitly before building: pip install pyinstaller==6.22.3")
        return 1

    # Verify PyQt6.QtWebEngineWidgets is installed before packaging
    if importlib.util.find_spec("PyQt6.QtWebEngineWidgets") is None:
        print("[!] ERROR: PyQt6.QtWebEngineWidgets is not installed in the active environment.")
        print("    Install PyQt6-WebEngine before building so web_view_tab works in frozen mode.")
        return 1

    # Guard: Windows file locking prevents overwriting a running executable and its DLLs
    try:
        import psutil
        running = [
            p.info["pid"] for p in psutil.process_iter(["name", "pid"])
            if p.info.get("name") and p.info["name"].lower() in ("kokertechai.exe", "kokertechai")
        ]
        if running:
            print(f"[!] ERROR: KokertechAI.exe is currently running (PID {running}).")
            print("    Windows file locking prevents overwriting active binaries.")
            print("    Please close the running KokertechAI window and re-run this script.")
            return 1
    except (ImportError, OSError):
        pass

    icon_path = os.path.join(WORKSPACE_DIR, "kokertech.ico")
    main_script = os.path.join(WORKSPACE_DIR, "main.py")
    version_file = os.path.join(WORKSPACE_DIR, "build", "version_info.txt")
    stage_root = os.path.join(WORKSPACE_DIR, "build", "staged_data")

    v_tuple, v_str = get_project_version(WORKSPACE_DIR)
    create_version_info_file(version_file, version_tuple=v_tuple, version_str=v_str)

    sep = os.pathsep
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--name=KokertechAI",
        "--windowed",
        "--clean",
        "--noconfirm",
        f"--icon={icon_path}",
        f"--version-file={version_file}",
    ]

    for folder in BUNDLE_DATA_FOLDERS:
        staged_path = _stage_bundle_folder(WORKSPACE_DIR, stage_root, folder)
        cmd.append(f"--add-data={staged_path}{sep}{folder}")

    cmd.extend([
        f"--add-data={icon_path}{sep}.",
        f"--add-data={os.path.join(WORKSPACE_DIR, 'kokertech_icon.png')}{sep}.",
    ])

    for mod in (*CORE_HIDDEN_IMPORTS, *PLUGIN_HIDDEN_IMPORTS):
        cmd.append(f"--hidden-import={mod}")

    cmd.extend([
        "--collect-all=llama_cpp",
        "--collect-submodules=PyQt6.QtWebEngineCore",
        "--collect-submodules=PyQt6.QtWebEngineWidgets",
        "--collect-data=PyQt6.QtWebEngineCore",
        "--exclude-module=tests",
        "--exclude-module=pytest",
    ])

    if importlib.util.find_spec("pyarrow") is not None:
        cmd.append("--collect-all=pyarrow")

    # Explicitly bundle llama_cpp shared libraries if available (DLLs only; omit .lib/.h/cmake bloat)
    try:
        import llama_cpp
        llama_pkg = os.path.dirname(llama_cpp.__file__)
        llama_lib = os.path.join(llama_pkg, "lib")
        if os.path.isdir(llama_lib):
            cmd.append(f"--add-binary={llama_lib}/*.dll{sep}llama_cpp/lib")
    except ImportError:
        pass

    if is_onefile:
        cmd.append("--onefile")
    else:
        cmd.append("--onedir")

    cmd.append(main_script)

    print("=" * 60)
    print("  KokertechAI — PyInstaller Executable Builder")
    print("=" * 60)
    print(f"Target: {main_script}")
    print(f"Mode:   {'One-File' if is_onefile else 'One-Directory'}")
    print("-" * 60)

    ret = subprocess.call(cmd, cwd=WORKSPACE_DIR)  # noqa: S603
    if ret == 0:
        if not is_onefile:
            pruned = _prune_bundle_bloat(dist_dir)
            if pruned:
                print(f"[OK] Pruned {pruned} build-only SDK artifact(s) (*.lib/*.h/*.hpp/cmake) from _internal/.")
        dist_models = os.path.join(dist_dir, "models")
        os.makedirs(dist_models, exist_ok=True)
        readme_path = os.path.join(dist_models, "README.txt")
        if not os.path.exists(readme_path):
            try:
                with open(readme_path, "w", encoding="utf-8") as f:
                    f.write(
                        "Place your .gguf model files in this folder, or select a custom models directory in Settings.\n\n"
                        "Recommended Architectures & Quantizations:\n"
                        "- 4GB-8GB VRAM / RAM: Q4_K_M or Q5_K_M (e.g. Qwen2.5-Coder-7B-Instruct-Q4_K_M.gguf)\n"
                        "- 8GB-16GB VRAM / RAM: Q5_K_M or Q8_0 (e.g. Qwen2.5-Coder-14B-Instruct-Q5_K_M.gguf)\n"
                        "- 16GB+ VRAM / RAM: Q8_0 or 32B models\n"
                    )
            except OSError as e:
                print(f"[!] Warning: could not write models README: {e}")
        for asset_file in ("kokertech.ico", "kokertech_icon.png", "LICENSE", "README.md"):
            src = os.path.join(WORKSPACE_DIR, asset_file)
            dst = os.path.join(dist_dir, asset_file)
            if os.path.exists(src) and not os.path.exists(dst):
                try:
                    shutil.copy2(src, dst)
                except OSError as e:
                    print(f"[!] Warning: could not copy {asset_file} to dist: {e}")

        exe_path = os.path.join(dist_dir, "KokertechAI.exe")
        if not args.__dict__.get("skip_smoke_test") and os.path.isfile(exe_path):
            smoke_rc = smoke_test_bundle(dist_dir, onefile=is_onefile)
            if smoke_rc != 0:
                return smoke_rc

        print("\n" + "=" * 60)
        print("BUILD SUCCESSFUL!")
        print(f"Output available in: {dist_dir}")
        print("=" * 60)
    else:
        print(f"\nBUILD FAILED with exit code {ret}")
    return ret


if __name__ == "__main__":
    sys.exit(main())
