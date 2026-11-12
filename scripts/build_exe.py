#!/usr/bin/env python3
"""
build_exe.py — PyInstaller packaging helper for KokertechAI.

Builds a standalone Windows executable for KokertechAI into dist/KokertechAI.

Usage:
    python scripts/build_exe.py
    python scripts/build_exe.py --onefile
"""

import os
import sys
import subprocess
import argparse
import re
from typing import Tuple

WORKSPACE_DIR = os.environ.get(
    "KOKERTECH_WORKSPACE_DIR",
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)


def get_project_version(workspace_dir: str = WORKSPACE_DIR) -> Tuple[Tuple[int, int, int, int], str]:
    """Extract current project version from CHANGELOG.md or fallback to default [EXT-34]."""
    changelog = os.path.join(workspace_dir, "CHANGELOG.md")
    version_str = "0.37.0"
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
            version_str = "0.37.0"
    for candidate in ("version.py", "main.py", "config.py"):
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
                version_str = "0.37.0"
    return (0, 37, 0, 0), version_str


def create_version_info_file(
    output_path: str,
    version_tuple: Tuple[int, int, int, int] = (0, 37, 0, 0),
    version_str: str = "0.37.0",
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


def main():
    parser = argparse.ArgumentParser(description="Package KokertechAI into a Windows executable")
    parser.add_argument("--onefile", action="store_true", help="Package into a single standalone .exe")
    parser.add_argument("--onedir", action="store_true", help="Package into a directory (default)")
    args = parser.parse_args()

    # Verify PyInstaller is installed
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        print("[!] ERROR: PyInstaller is not installed in the active environment.")
        print("    Please install it explicitly before building: pip install pyinstaller==6.12.0")
        return 1

    # Guard: Windows file locking prevents overwriting a running executable and its DLLs
    try:
        import psutil
        running = [
            p.info['pid'] for p in psutil.process_iter(['name', 'pid'])
            if p.info.get('name') and p.info['name'].lower() in ('kokertechai.exe', 'kokertechai')
        ]
        if running:
            print(f"[!] ERROR: KokertechAI.exe is currently running (PID {running}).")
            print("    Windows file locking prevents overwriting active binaries.")
            print("    Please close the running KokertechAI window and re-run this script.")
            return 1
    except (ImportError, OSError):
        pass  # noqa: S110

    icon_path = os.path.join(WORKSPACE_DIR, "kokertech.ico")
    main_script = os.path.join(WORKSPACE_DIR, "main.py")
    version_file = os.path.join(WORKSPACE_DIR, "build", "version_info.txt")

    v_tuple, v_str = get_project_version(WORKSPACE_DIR)
    create_version_info_file(version_file, version_tuple=v_tuple, version_str=v_str)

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
        f"--add-data={os.path.join(WORKSPACE_DIR, 'assets')};assets",
        f"--add-data={icon_path};.",
        f"--add-data={os.path.join(WORKSPACE_DIR, 'kokertech_icon.png')};.",
        f"--add-data={os.path.join(WORKSPACE_DIR, 'plugins')};plugins",
        f"--add-data={os.path.join(WORKSPACE_DIR, 'vault')};vault",
        f"--add-data={os.path.join(WORKSPACE_DIR, 'services')};services",
        f"--add-data={os.path.join(WORKSPACE_DIR, 'tabs')};tabs",
        f"--add-data={os.path.join(WORKSPACE_DIR, 'cli')};cli",
        f"--add-data={os.path.join(WORKSPACE_DIR, 'subagents')};subagents",
        f"--add-data={os.path.join(WORKSPACE_DIR, 'agent')};agent",
        f"--add-data={os.path.join(WORKSPACE_DIR, 'static')};static",
        f"--add-data={os.path.join(WORKSPACE_DIR, 'templates')};templates",
        "--hidden-import=PyQt6",
        "--hidden-import=PyQt6.QtCore",
        "--hidden-import=PyQt6.QtGui",
        "--hidden-import=PyQt6.QtWidgets",
        "--hidden-import=PyQt6.QtWebEngineCore",
        "--hidden-import=PyQt6.QtWebEngineWidgets",
        "--hidden-import=logging_config",
        "--hidden-import=config",
        "--hidden-import=ai_base",
        "--hidden-import=memory_vault",
        "--hidden-import=kokertechController",
        "--hidden-import=vault",
        "--hidden-import=services",
        "--hidden-import=tabs",
        "--hidden-import=cli",
        "--hidden-import=cli.commands",
        "--hidden-import=cli.session",
        "--collect-all=llama_cpp",
        "--collect-all=PyQt6_WebEngine",
        "--exclude-module=tests",
        "--exclude-module=pytest",
    ]

    # Explicitly bundle llama_cpp shared libraries if available
    try:
        import llama_cpp
        llama_pkg = os.path.dirname(llama_cpp.__file__)
        llama_lib = os.path.join(llama_pkg, "lib")
        if os.path.isdir(llama_lib):
            cmd.append(f"--add-data={llama_lib};llama_cpp/lib")
            cmd.append(f"--add-binary={llama_lib}/*.dll;llama_cpp/lib")
    except ImportError:
        pass

    if args.__dict__.get("onefile"):
        cmd.append("--onefile")
    else:
        cmd.append("--onedir")

    cmd.append(main_script)

    print("=" * 60)
    print("  KokertechAI — PyInstaller Executable Builder")
    print("=" * 60)
    print(f"Target: {main_script}")
    print(f"Mode:   {'One-File' if args.onefile else 'One-Directory'}")
    print("-" * 60)

    ret = subprocess.call(cmd, cwd=WORKSPACE_DIR)  # noqa: S603
    if ret == 0:
        dist_dir = os.path.join(WORKSPACE_DIR, "dist", "KokertechAI")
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
            except OSError:
                pass
        for asset_file in ("kokertech.ico", "kokertech_icon.png", "LICENSE", "README.md"):
            src = os.path.join(WORKSPACE_DIR, asset_file)
            dst = os.path.join(dist_dir, asset_file)
            if os.path.exists(src) and not os.path.exists(dst):
                try:
                    import shutil
                    shutil.copy2(src, dst)
                except OSError as e:
                    print(f"[!] Warning: could not copy {asset_file} to dist: {e}")
        print("\n" + "=" * 60)
        print("BUILD SUCCESSFUL!")
        print(f"Output available in: {dist_dir}")
        print("=" * 60)
    else:
        print(f"\nBUILD FAILED with exit code {ret}")
    return ret


if __name__ == "__main__":
    sys.exit(main())
