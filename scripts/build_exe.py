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

WORKSPACE_DIR = os.environ.get(
    "KOKERTECH_WORKSPACE_DIR",
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)


def main():
    parser = argparse.ArgumentParser(description="Package KokertechAI into a Windows executable")
    parser.add_argument("--onefile", action="store_true", help="Package into a single standalone .exe")
    parser.add_argument("--onedir", action="store_true", help="Package into a directory (default)")
    args = parser.parse_args()

    # Verify PyInstaller is installed
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        print("[..] PyInstaller not found. Installing via pip...")
        subprocess.check_call([sys.executable, "-m", "pip", "install", "pyinstaller"])  # noqa: S603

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

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--name=KokertechAI",
        "--windowed",
        "--clean",
        "--noconfirm",
        f"--icon={icon_path}",
        f"--add-data={os.path.join(WORKSPACE_DIR, 'assets')};assets",
        f"--add-data={icon_path};.",
        f"--add-data={os.path.join(WORKSPACE_DIR, 'kokertech_icon.png')};.",
        f"--add-data={os.path.join(WORKSPACE_DIR, 'plugins')};plugins",
        f"--add-data={os.path.join(WORKSPACE_DIR, 'vault')};vault",
        f"--add-data={os.path.join(WORKSPACE_DIR, 'services')};services",
        f"--add-data={os.path.join(WORKSPACE_DIR, 'tabs')};tabs",
        f"--add-data={os.path.join(WORKSPACE_DIR, '.agents')};.agents",
        f"--add-data={os.path.join(WORKSPACE_DIR, 'conductor')};conductor",
        f"--add-data={os.path.join(WORKSPACE_DIR, 'cli')};cli",
        f"--add-data={os.path.join(WORKSPACE_DIR, 'subagents')};subagents",
        f"--add-data={os.path.join(WORKSPACE_DIR, 'agent')};agent",
        f"--add-data={os.path.join(WORKSPACE_DIR, 'static')};static",
        "--hidden-import=PyQt6",
        "--hidden-import=PyQt6.QtCore",
        "--hidden-import=PyQt6.QtGui",
        "--hidden-import=PyQt6.QtWidgets",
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
                        "Place your .gguf model files in this folder, or select a custom models directory in Settings.\n"
                    )
            except OSError:
                pass
        for cfg_file in ("app_settings.json", "user_identity.json", "kokertech.ico", "kokertech_icon.png"):
            src = os.path.join(WORKSPACE_DIR, cfg_file)
            dst = os.path.join(dist_dir, cfg_file)
            if os.path.exists(src) and not os.path.exists(dst):
                try:
                    import shutil
                    shutil.copy2(src, dst)
                except OSError as e:
                    print(f"[!] Warning: could not copy {cfg_file} to dist: {e}")
        print("\n" + "=" * 60)
        print("BUILD SUCCESSFUL!")
        print(f"Output available in: {dist_dir}")
        print("=" * 60)
    else:
        print(f"\nBUILD FAILED with exit code {ret}")
    return ret


if __name__ == "__main__":
    sys.exit(main())
