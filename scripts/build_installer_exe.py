#!/usr/bin/env python3
# ruff: noqa: T201
"""
build_installer_exe.py — Self-Contained Windows Setup Wizard Builder for KokertechAI.

Packages the frozen PyInstaller KokertechAI bundle (`dist/KokertechAI`), Piper ONNX
neural TTS voice models (`voice_models/`), and hardware-accelerated ggml/Vulkan
runtime libraries (`models/lp/*.dll`) into a single portable native Windows GUI
installer executable (`dist/KokertechAI_Setup.exe`).

Key properties of the generated `KokertechAI_Setup.exe`:
  - Copyable to ANY USB stick, external SSD, network share, or local drive.
  - Native High-DPI WinForms Setup Wizard compiled via built-in Windows `.NET 4.x`
    `csc.exe` (installed out-of-the-box on every Windows 10/11 PC — zero Python or
    third-party unpacker required on the target machine).
  - Pre-fills `<CurrentDrive>:\\KokertechAI` on whichever drive the `.exe` is opened from,
    with Browse picker, live free-space check, Portable Mode (`.portable`), Desktop/Start
    Menu shortcuts, automatic sidecar `.gguf` model copy, optional SHA-256-verified
    starter model download, and one-click Launch.
  - Streams Zip64 entries directly from the `.exe` offset to the target drive via a
    bounded `SubStream` (0 MB written to `%TEMP%`).
  - Supports `--silent --dir="<path>" [--no-shortcuts] [--no-portable]` for headless CI
    and automated post-build smoke verification.

Usage:
    python scripts/build_installer_exe.py
    python scripts/build_installer_exe.py --rebuild-app
    python scripts/build_installer_exe.py --output dist/KokertechAI_Setup.exe
    python scripts/build_installer_exe.py --smoke-test
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import zipfile
from typing import Iterable, List, Optional, Tuple

WORKSPACE_DIR = os.environ.get(
    "KOKERTECH_WORKSPACE_DIR",
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
)

# Running as `python scripts/build_installer_exe.py` puts `scripts/` on sys.path,
# not the repo root, so `scripts.build_exe` would not resolve. Tests import this
# module through the rootdir package, which hid the breakage.
if WORKSPACE_DIR not in sys.path:
    sys.path.insert(0, WORKSPACE_DIR)

from scripts.build_exe import get_project_version  # noqa: E402

TRAILER_MAGIC = b"KTSETUP1"
TRAILER_STRUCT = struct.Struct("<8sQQQ")  # magic(8), zip_offset(8), zip_length(8), entry_count(8)
TRAILER_SIZE = TRAILER_STRUCT.size  # 32 bytes

# Windows CreateProcess rejects PE executables >= 4 GiB; leave a 4 MiB safety margin.
MAX_WINDOWS_EXE_BYTES = (4 * 1024 * 1024 * 1024) - (4 * 1024 * 1024)

STARTER_MODEL_URL = (
    "https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/main/"
    "qwen2.5-0.5b-instruct-q4_k_m.gguf"
)
STARTER_MODEL_NAME = "qwen2.5-0.5b-instruct-q4_k_m.gguf"
STARTER_MODEL_BYTES = 491400032
STARTER_MODEL_SHA256 = "74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db"


def find_csc_compiler() -> Optional[str]:
    """Locate the built-in Windows .NET Framework 4.x C# compiler (csc.exe)."""
    windir = os.environ.get("WINDIR") or r"C:\Windows"
    candidates = [
        os.path.join(windir, "Microsoft.NET", "Framework64", "v4.0.30319", "csc.exe"),
        os.path.join(windir, "Microsoft.NET", "Framework", "v4.0.30319", "csc.exe"),
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    return shutil.which("csc") or shutil.which("csc.exe")


def build_trailer_bytes(zip_offset: int, zip_length: int, entry_count: int) -> bytes:
    """Pack the 32-byte EOF footer locating the embedded Zip64 payload."""
    if zip_offset < 0 or zip_length <= 0 or entry_count <= 0:
        raise ValueError(
            f"Invalid trailer geometry: offset={zip_offset}, length={zip_length}, entries={entry_count}"
        )
    return TRAILER_STRUCT.pack(TRAILER_MAGIC, zip_offset, zip_length, entry_count)


def parse_trailer_bytes(data: bytes) -> Tuple[int, int, int]:
    """Parse and validate a 32-byte EOF footer, returning (zip_offset, zip_length, entry_count)."""
    if len(data) != TRAILER_SIZE:
        raise ValueError(f"Expected {TRAILER_SIZE} trailer bytes, got {len(data)}")
    magic, zip_offset, zip_length, entry_count = TRAILER_STRUCT.unpack(data)
    if magic != TRAILER_MAGIC:
        raise ValueError(f"Invalid installer trailer magic: {magic!r}")
    return int(zip_offset), int(zip_length), int(entry_count)


def generate_helper_scripts() -> dict[str, str]:
    """Return standalone post-install helper scripts bundled into the installed root."""
    ps1_downloader = f"""# Download_Starter_Model.ps1 — Standalone SHA-256 Verified GGUF Downloader for KokertechAI
param(
    [ValidateSet("compact", "balanced", "standard")]
    [string]$Tier = ""
)
$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
$ModelsDir = Join-Path $ScriptDir "models"
New-Item -ItemType Directory -Force -Path $ModelsDir | Out-Null

$Catalog = @{{
    "compact" = @{{
        Name = "{STARTER_MODEL_NAME}"
        Label = "Qwen 2.5 0.5B Instruct (Compact - 468 MB)"
        Url = "{STARTER_MODEL_URL}"
        Bytes = {STARTER_MODEL_BYTES}
        Sha256 = "{STARTER_MODEL_SHA256}"
    }}
    "balanced" = @{{
        Name = "qwen2.5-1.5b-instruct-q4_k_m.gguf"
        Label = "Qwen 2.5 1.5B Instruct (Balanced - 1.0 GB)"
        Url = "https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/main/qwen2.5-1.5b-instruct-q4_k_m.gguf"
        Bytes = 1117320736
        Sha256 = "6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e"
    }}
    "standard" = @{{
        Name = "qwen2.5-3b-instruct-q4_k_m.gguf"
        Label = "Qwen 2.5 3B Instruct (Recommended - 2.0 GB)"
        Url = "https://huggingface.co/Qwen/Qwen2.5-3B-Instruct-GGUF/resolve/main/qwen2.5-3b-instruct-q4_k_m.gguf"
        Bytes = 2104932768
        Sha256 = "626b4a6678b86442240e33df819e00132d3ba7dddfe1cdc4fbb18e0a9615c62d"
    }}
}}

if (-not $Tier) {{
    Write-Host "============================================================" -ForegroundColor Cyan
    Write-Host "  KokertechAI — Standalone Starter Model Downloader" -ForegroundColor Cyan
    Write-Host "============================================================" -ForegroundColor Cyan
    Write-Host "  [1] Compact  : Qwen 2.5 0.5B (~468 MB) - Fast, any CPU"
    Write-Host "  [2] Balanced : Qwen 2.5 1.5B (~1.0 GB) - Great speed & quality"
    Write-Host "  [3] Standard : Qwen 2.5 3B   (~2.0 GB) - Recommended default"
    Write-Host "  [Q] Quit"
    $Choice = Read-Host "Select model [1/2/3, default=1]"
    if ($Choice -match "^[qQ]") {{ exit 0 }}
    if ($Choice -eq "2") {{ $Tier = "balanced" }}
    elseif ($Choice -eq "3") {{ $Tier = "standard" }}
    else {{ $Tier = "compact" }}
}}

$Spec = $Catalog[$Tier]
$Dest = Join-Path $ModelsDir $Spec.Name
$Tmp = "$Dest.downloading"
Write-Host "Downloading $($Spec.Label)..." -ForegroundColor Green
Write-Host "Source: $($Spec.Url)"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
Invoke-WebRequest -Uri $Spec.Url -OutFile $Tmp -UseBasicParsing
$ActualBytes = (Get-Item $Tmp).Length
if ($ActualBytes -ne $Spec.Bytes) {{
    Remove-Item -Force $Tmp -ErrorAction SilentlyContinue
    throw "Byte length mismatch: expected $($Spec.Bytes), got $ActualBytes"
}}
$ActualHash = (Get-FileHash -Path $Tmp -Algorithm SHA256).Hash.ToLowerInvariant()
if ($ActualHash -ne $Spec.Sha256.ToLowerInvariant()) {{
    Remove-Item -Force $Tmp -ErrorAction SilentlyContinue
    throw "SHA-256 mismatch: expected $($Spec.Sha256), got $ActualHash"
}}
Move-Item -Force -Path $Tmp -Destination $Dest
Write-Host "Verified & saved to: $Dest" -ForegroundColor Green
"""

    cmd_downloader = (
        "@echo off\r\n"
        "powershell -NoProfile -ExecutionPolicy Bypass -File \"%~dp0Download_Starter_Model.ps1\" %*\r\n"
        "pause\r\n"
    )

    cmd_uninstaller = (
        "@echo off\r\n"
        "setlocal\r\n"
        "title KokertechAI Shortcut Cleanup\r\n"
        "echo Removing KokertechAI Desktop and Start Menu shortcuts...\r\n"
        "if exist \"%USERPROFILE%\\Desktop\\KokertechAI.lnk\" del /f /q \"%USERPROFILE%\\Desktop\\KokertechAI.lnk\"\r\n"
        "if exist \"%APPDATA%\\Microsoft\\Windows\\Start Menu\\Programs\\KokertechAI.lnk\" (\r\n"
        "    del /f /q \"%APPDATA%\\Microsoft\\Windows\\Start Menu\\Programs\\KokertechAI.lnk\"\r\n"
        ")\r\n"
        "echo Shortcuts removed. To completely remove KokertechAI, delete this folder.\r\n"
        "pause\r\n"
    )

    return {
        "Download_Starter_Model.ps1": ps1_downloader,
        "Download_Starter_Model.cmd": cmd_downloader,
        "Uninstall_Shortcuts.cmd": cmd_uninstaller,
    }


def collect_payload_entries(
    workspace_dir: str,
    dist_app_dir: str,
    include_voices: bool = True,
    include_lp_dlls: bool = True,
) -> List[Tuple[str, str]]:
    """Collect (source_abs_path, archive_rel_path) pairs for the installer payload."""
    if not os.path.isdir(dist_app_dir):
        raise FileNotFoundError(f"Frozen bundle directory not found: {dist_app_dir}")
    exe_file = os.path.join(dist_app_dir, "KokertechAI.exe")
    if not os.path.isfile(exe_file):
        raise FileNotFoundError(f"Frozen executable missing: {exe_file}")

    seen_arcnames: set[str] = set()
    entries: List[Tuple[str, str]] = []

    def _add_file(src_path: str, arc_rel: str) -> None:
        norm_arc = arc_rel.replace("\\", "/").lstrip("/")
        key = norm_arc.lower()
        if key in seen_arcnames:
            return
        seen_arcnames.add(key)
        entries.append((src_path, norm_arc))

    # 1. Core frozen PyInstaller bundle (`dist/KokertechAI/**`)
    for root, dirs, files in os.walk(dist_app_dir):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for fname in sorted(files):
            if fname.endswith((".pyc", ".pyo")):
                continue
            full_path = os.path.join(root, fname)
            rel_path = os.path.relpath(full_path, dist_app_dir)
            _add_file(full_path, rel_path)

    # 2. Piper ONNX neural voice models -> `_internal/voice_models/`
    if include_voices:
        voices_dir = os.path.join(workspace_dir, "voice_models")
        if os.path.isdir(voices_dir):
            for fname in sorted(os.listdir(voices_dir)):
                if fname.endswith((".onnx", ".onnx.json", ".json")):
                    full_path = os.path.join(voices_dir, fname)
                    if os.path.isfile(full_path):
                        _add_file(full_path, f"_internal/voice_models/{fname}")

    # 3. Hardware-accelerated Vulkan / CPU ggml backend DLLs -> `_internal/models/lp/`
    if include_lp_dlls:
        lp_dir = os.path.join(workspace_dir, "models", "lp")
        if os.path.isdir(lp_dir):
            for fname in sorted(os.listdir(lp_dir)):
                if fname.lower().endswith(".dll"):
                    full_path = os.path.join(lp_dir, fname)
                    if os.path.isfile(full_path):
                        _add_file(full_path, f"_internal/models/lp/{fname}")

    # 4. Bundled grammar files (if any exist in `data/grammars/`)
    grammars_dir = os.path.join(workspace_dir, "data", "grammars")
    if os.path.isdir(grammars_dir):
        for fname in sorted(os.listdir(grammars_dir)):
            full_path = os.path.join(grammars_dir, fname)
            if os.path.isfile(full_path):
                _add_file(full_path, f"data/grammars/{fname}")
                _add_file(full_path, f"_internal/data/grammars/{fname}")

    return entries


def generate_csharp_installer_source(
    version_str: str,
    uncompressed_bytes: int,
) -> str:
    """Return C# 5 compatible WinForms Setup Wizard source for .NET Framework 4.x csc.exe."""
    asm_ver = version_str if version_str.count(".") == 3 else f"{version_str}.0"
    required_mb = max(100, int(round(uncompressed_bytes / (1024.0 * 1024.0))))

    return f'''using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Net;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Windows.Forms;

[assembly: AssemblyTitle("KokertechAI Setup Wizard")]
[assembly: AssemblyDescription("Standalone Portable & Desktop Installer for KokertechAI")]
[assembly: AssemblyCompany("KokertechAI")]
[assembly: AssemblyProduct("KokertechAI")]
[assembly: AssemblyCopyright("Copyright (C) 2026 Kokertech Pty Ltd (Jacques de Koker)")]
[assembly: AssemblyVersion("{asm_ver}")]
[assembly: AssemblyFileVersion("{asm_ver}")]

namespace KokertechSetup
{{
    internal sealed class SubStream : Stream
    {{
        private readonly Stream _baseStream;
        private readonly long _offset;
        private readonly long _length;
        private long _position;

        public SubStream(Stream baseStream, long offset, long length)
        {{
            _baseStream = baseStream;
            _offset = offset;
            _length = length;
            _position = 0;
            _baseStream.Seek(_offset, SeekOrigin.Begin);
        }}

        public override bool CanRead {{ get {{ return true; }} }}
        public override bool CanSeek {{ get {{ return true; }} }}
        public override bool CanWrite {{ get {{ return false; }} }}
        public override long Length {{ get {{ return _length; }} }}

        public override long Position
        {{
            get {{ return _position; }}
            set {{ Seek(value, SeekOrigin.Begin); }}
        }}

        public override void Flush() {{ }}

        public override int Read(byte[] buffer, int offset, int count)
        {{
            long remaining = _length - _position;
            if (remaining <= 0) return 0;
            if (count > remaining) count = (int)remaining;
            _baseStream.Seek(_offset + _position, SeekOrigin.Begin);
            int read = _baseStream.Read(buffer, offset, count);
            _position += read;
            return read;
        }}

        public override long Seek(long offset, SeekOrigin origin)
        {{
            long target = _position;
            if (origin == SeekOrigin.Begin) target = offset;
            else if (origin == SeekOrigin.Current) target = _position + offset;
            else if (origin == SeekOrigin.End) target = _length + offset;
            if (target < 0) target = 0;
            if (target > _length) target = _length;
            _position = target;
            _baseStream.Seek(_offset + _position, SeekOrigin.Begin);
            return _position;
        }}

        public override void SetLength(long value) {{ throw new NotSupportedException(); }}
        public override void Write(byte[] buffer, int offset, int count) {{ throw new NotSupportedException(); }}
    }}

    internal sealed class PayloadFooter
    {{
        public long ZipOffset;
        public long ZipLength;
        public ulong EntryCount;
    }}

    internal static class InstallerCore
    {{
        public const string VersionString = "{version_str}";
        public const long RequiredMegabytes = {required_mb}L;
        public const string StarterModelName = "{STARTER_MODEL_NAME}";
        public const string StarterModelUrl = "{STARTER_MODEL_URL}";
        public const long StarterModelBytes = {STARTER_MODEL_BYTES}L;
        public const string StarterModelSha256 = "{STARTER_MODEL_SHA256}";

        public static PayloadFooter ReadFooter(string exePath)
        {{
            using (FileStream fs = new FileStream(exePath, FileMode.Open, FileAccess.Read, FileShare.Read))
            {{
                if (fs.Length < 64)
                    throw new InvalidDataException("Installer executable is truncated.");
                fs.Seek(-32, SeekOrigin.End);
                byte[] buf = new byte[32];
                int read = fs.Read(buf, 0, 32);
                if (read != 32)
                    throw new InvalidDataException("Could not read 32-byte installer footer.");
                string magic = Encoding.ASCII.GetString(buf, 0, 8);
                if (magic != "KTSETUP1")
                    throw new InvalidDataException("Installer payload signature (KTSETUP1) not found.");

                PayloadFooter footer = new PayloadFooter();
                footer.ZipOffset = BitConverter.ToInt64(buf, 8);
                footer.ZipLength = BitConverter.ToInt64(buf, 16);
                footer.EntryCount = BitConverter.ToUInt64(buf, 24);
                if (footer.ZipOffset <= 0 || footer.ZipLength <= 0 || (footer.ZipOffset + footer.ZipLength + 32) > fs.Length)
                    throw new InvalidDataException("Installer payload offsets are out of bounds.");
                return footer;
            }}
        }}

        public static string GetDefaultTargetDir(string exePath)
        {{
            try
            {{
                string fullExe = Path.GetFullPath(exePath);
                string root = Path.GetPathRoot(fullExe);
                if (!string.IsNullOrEmpty(root))
                    return Path.Combine(root, "KokertechAI");
            }}
            catch (Exception)
            {{
            }}
            return @"C:\\KokertechAI";
        }}

        public static List<string> FindSidecarGgufFiles(string exePath)
        {{
            List<string> found = new List<string>();
            try
            {{
                string exeDir = Path.GetDirectoryName(Path.GetFullPath(exePath));
                if (string.IsNullOrEmpty(exeDir) || !Directory.Exists(exeDir))
                    return found;

                foreach (string f in Directory.GetFiles(exeDir, "*.gguf", SearchOption.TopDirectoryOnly))
                    found.Add(f);

                string sideModels = Path.Combine(exeDir, "models");
                if (Directory.Exists(sideModels))
                {{
                    foreach (string f in Directory.GetFiles(sideModels, "*.gguf", SearchOption.AllDirectories))
                        found.Add(f);
                }}
            }}
            catch (Exception)
            {{
            }}
            return found;
        }}

        public static void EnsureTargetNotLocked(string targetDir)
        {{
            string targetExe = Path.Combine(targetDir, "KokertechAI.exe");
            if (!File.Exists(targetExe)) return;
            try
            {{
                using (FileStream fs = new FileStream(targetExe, FileMode.Open, FileAccess.ReadWrite, FileShare.None))
                {{
                }}
            }}
            catch (IOException)
            {{
                throw new IOException(
                    "KokertechAI.exe is currently running from " + targetDir +
                    ". Please close KokertechAI and retry installation."
                );
            }}
        }}

        public static void CreateShortcut(string shortcutPath, string targetExe, string workingDir, string iconPath)
        {{
            Type shellType = Type.GetTypeFromProgID("WScript.Shell");
            if (shellType == null) return;
            object shell = Activator.CreateInstance(shellType);
            object shortcut = shellType.InvokeMember(
                "CreateShortcut",
                BindingFlags.InvokeMethod,
                null,
                shell,
                new object[] {{ shortcutPath }}
            );
            Type scType = shortcut.GetType();
            scType.InvokeMember("TargetPath", BindingFlags.SetProperty, null, shortcut, new object[] {{ targetExe }});
            scType.InvokeMember("WorkingDirectory", BindingFlags.SetProperty, null, shortcut, new object[] {{ workingDir }});
            scType.InvokeMember("Description", BindingFlags.SetProperty, null, shortcut, new object[] {{ "KokertechAI Offline AI Desktop Platform" }});
            if (File.Exists(iconPath))
                scType.InvokeMember("IconLocation", BindingFlags.SetProperty, null, shortcut, new object[] {{ iconPath }});
            scType.InvokeMember("Save", BindingFlags.InvokeMethod, null, shortcut, null);
        }}

        public static void RunInstall(
            string exePath,
            string targetDir,
            bool portableMode,
            bool desktopShortcut,
            bool startMenuShortcut,
            bool copySidecarModels,
            bool downloadStarterModel,
            Func<bool> isCancelled,
            Action<int, string> onProgress,
            Action<string> onLog
        )
        {{
            string fullTarget = Path.GetFullPath(targetDir.Trim());
            EnsureTargetNotLocked(fullTarget);
            Directory.CreateDirectory(fullTarget);

            string targetPrefix = fullTarget.EndsWith(Path.DirectorySeparatorChar.ToString())
                ? fullTarget
                : fullTarget + Path.DirectorySeparatorChar;

            PayloadFooter footer = ReadFooter(exePath);
            onLog("Opening embedded Zip64 package (" + (footer.ZipLength / (1024 * 1024)) + " MB compressed)...");

            int extractedCount = 0;
            long extractedBytes = 0;
            byte[] copyBuf = new byte[262144];
            Stopwatch sw = Stopwatch.StartNew();

            using (FileStream exeFs = new FileStream(exePath, FileMode.Open, FileAccess.Read, FileShare.Read))
            using (SubStream sub = new SubStream(exeFs, footer.ZipOffset, footer.ZipLength))
            using (ZipArchive archive = new ZipArchive(sub, ZipArchiveMode.Read, false))
            {{
                int totalEntries = archive.Entries.Count;
                for (int i = 0; i < totalEntries; i++)
                {{
                    if (isCancelled != null && isCancelled())
                        throw new OperationCanceledException("Installation cancelled by user.");

                    ZipArchiveEntry entry = archive.Entries[i];
                    string relPath = entry.FullName.Replace('/', Path.DirectorySeparatorChar);
                    if (string.IsNullOrEmpty(relPath)) continue;

                    string destPath = Path.GetFullPath(Path.Combine(fullTarget, relPath));
                    if (!destPath.StartsWith(targetPrefix, StringComparison.OrdinalIgnoreCase) &&
                        !string.Equals(destPath, fullTarget, StringComparison.OrdinalIgnoreCase))
                    {{
                        throw new InvalidDataException("Blocked unsafe archive path: " + entry.FullName);
                    }}

                    if (entry.FullName.EndsWith("/") || entry.FullName.EndsWith("\\\\"))
                    {{
                        Directory.CreateDirectory(destPath);
                        continue;
                    }}

                    string parentDir = Path.GetDirectoryName(destPath);
                    if (!string.IsNullOrEmpty(parentDir))
                        Directory.CreateDirectory(parentDir);

                    using (Stream inStream = entry.Open())
                    using (FileStream outStream = new FileStream(destPath, FileMode.Create, FileAccess.Write, FileShare.None))
                    {{
                        int r;
                        while ((r = inStream.Read(copyBuf, 0, copyBuf.Length)) > 0)
                        {{
                            if (isCancelled != null && isCancelled())
                                throw new OperationCanceledException("Installation cancelled by user.");
                            outStream.Write(copyBuf, 0, r);
                            extractedBytes += r;
                        }}
                    }}

                    extractedCount++;
                    if (i % 15 == 0 || i == totalEntries - 1)
                    {{
                        int permille = totalEntries > 0 ? (int)((i + 1) * 900L / totalEntries) : 900;
                        double sec = Math.Max(0.1, sw.Elapsed.TotalSeconds);
                        double mbPerSec = (extractedBytes / (1024.0 * 1024.0)) / sec;
                        string label = string.Format(
                            "Extracting [{{0}}/{{1}}] ({{2:0.0}} MB/s): {{3}}",
                            i + 1,
                            totalEntries,
                            mbPerSec,
                            entry.Name
                        );
                        onProgress(permille, label);
                    }}
                }}
            }}

            // Create runtime writable workspace folders
            Directory.CreateDirectory(Path.Combine(fullTarget, "models"));
            Directory.CreateDirectory(Path.Combine(fullTarget, @"data\\logs"));
            Directory.CreateDirectory(Path.Combine(fullTarget, @"data\\grammars"));
            Directory.CreateDirectory(Path.Combine(fullTarget, "settings_backups"));

            string portableFile = Path.Combine(fullTarget, ".portable");
            if (portableMode)
            {{
                File.WriteAllText(
                    portableFile,
                    "KokertechAI portable workspace marker — keeps settings, vault, and models in this folder.\\r\\n",
                    Encoding.UTF8
                );
                onLog("Configured Portable Mode (.portable) in " + fullTarget);
            }}

            if (copySidecarModels)
            {{
                List<string> sidecars = FindSidecarGgufFiles(exePath);
                string destModelsDir = Path.Combine(fullTarget, "models");
                foreach (string srcModel in sidecars)
                {{
                    if (isCancelled != null && isCancelled())
                        throw new OperationCanceledException("Installation cancelled by user.");
                    string fileName = Path.GetFileName(srcModel);
                    string dstModel = Path.Combine(destModelsDir, fileName);
                    if (!string.Equals(Path.GetFullPath(srcModel), Path.GetFullPath(dstModel), StringComparison.OrdinalIgnoreCase) &&
                        !File.Exists(dstModel))
                    {{
                        onProgress(920, "Copying sidecar AI model: " + fileName + " ...");
                        onLog("Copying sidecar model: " + fileName);
                        File.Copy(srcModel, dstModel, false);
                    }}
                }}
            }}

            if (downloadStarterModel)
            {{
                string destModel = Path.Combine(Path.Combine(fullTarget, "models"), StarterModelName);
                if (!File.Exists(destModel))
                {{
                    DownloadStarterModelVerified(destModel, isCancelled, onProgress, onLog);
                }}
                else
                {{
                    onLog("Starter model already present: " + destModel);
                }}
            }}

            string installedExe = Path.Combine(fullTarget, "KokertechAI.exe");
            string installedIco = Path.Combine(fullTarget, "kokertech.ico");

            if (desktopShortcut)
            {{
                try
                {{
                    string desktopDir = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
                    if (!string.IsNullOrEmpty(desktopDir))
                    {{
                        string lnk = Path.Combine(desktopDir, "KokertechAI.lnk");
                        CreateShortcut(lnk, installedExe, fullTarget, installedIco);
                        onLog("Created Desktop shortcut: " + lnk);
                    }}
                }}
                catch (Exception ex)
                {{
                    onLog("Warning: Desktop shortcut skipped (" + ex.Message + ")");
                }}
            }}

            if (startMenuShortcut)
            {{
                try
                {{
                    string programsDir = Environment.GetFolderPath(Environment.SpecialFolder.Programs);
                    if (!string.IsNullOrEmpty(programsDir))
                    {{
                        string lnk = Path.Combine(programsDir, "KokertechAI.lnk");
                        CreateShortcut(lnk, installedExe, fullTarget, installedIco);
                        onLog("Created Start Menu shortcut: " + lnk);
                    }}
                }}
                catch (Exception ex)
                {{
                    onLog("Warning: Start Menu shortcut skipped (" + ex.Message + ")");
                }}
            }}

            string summaryJson = "{{\\n"
                + "  \\"version\\": \\"" + VersionString + "\\",\\n"
                + "  \\"installed_files\\": " + extractedCount + ",\\n"
                + "  \\"installed_bytes\\": " + extractedBytes + ",\\n"
                + "  \\"portable\\": " + (portableMode ? "true" : "false") + ",\\n"
                + "  \\"installed_at_utc\\": \\"" + DateTime.UtcNow.ToString("o") + "\\"\\n"
                + "}}\\n";
            File.WriteAllText(Path.Combine(fullTarget, "install_manifest.json"), summaryJson, Encoding.UTF8);

            onProgress(1000, "Installation complete! (" + extractedCount + " files installed)");
            onLog("SUCCESS: KokertechAI v" + VersionString + " installed to " + fullTarget);
        }}

        private static void DownloadStarterModelVerified(
            string destPath,
            Func<bool> isCancelled,
            Action<int, string> onProgress,
            Action<string> onLog
        )
        {{
            string tmpPath = destPath + ".downloading";
            onLog("Downloading starter model (" + StarterModelName + ", 468 MB)...");
            try
            {{
                ServicePointManager.SecurityProtocol = (SecurityProtocolType)3072; // Tls12
                HttpWebRequest req = (HttpWebRequest)WebRequest.Create(StarterModelUrl);
                req.UserAgent = "KokertechAI-Setup/" + VersionString;
                req.Timeout = 30000;
                req.ReadWriteTimeout = 60000;

                using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse())
                using (Stream netStream = resp.GetResponseStream())
                using (FileStream fileOut = new FileStream(tmpPath, FileMode.Create, FileAccess.Write, FileShare.None))
                using (SHA256 sha = SHA256.Create())
                {{
                    byte[] buf = new byte[524288];
                    long got = 0;
                    int r;
                    while ((r = netStream.Read(buf, 0, buf.Length)) > 0)
                    {{
                        if (isCancelled != null && isCancelled())
                            throw new OperationCanceledException("Download cancelled by user.");
                        fileOut.Write(buf, 0, r);
                        sha.TransformBlock(buf, 0, r, null, 0);
                        got += r;
                        int pct = (int)(got * 100L / StarterModelBytes);
                        onProgress(930 + (pct * 60 / 100), string.Format("Downloading starter model: {{0}}% ({{1}} / 468 MB)", pct, got / (1024 * 1024)));
                    }}
                    sha.TransformFinalBlock(new byte[0], 0, 0);
                    if (got != StarterModelBytes)
                        throw new InvalidDataException("Model size mismatch: got " + got + " bytes.");
                    StringBuilder hex = new StringBuilder(64);
                    foreach (byte b in sha.Hash) hex.Append(b.ToString("x2"));
                    if (!string.Equals(hex.ToString(), StarterModelSha256, StringComparison.OrdinalIgnoreCase))
                        throw new InvalidDataException("Model SHA-256 verification failed.");
                }}

                if (File.Exists(destPath)) File.Delete(destPath);
                File.Move(tmpPath, destPath);
                onLog("Verified & installed starter model: " + destPath);
            }}
            catch (Exception)
            {{
                try {{ if (File.Exists(tmpPath)) File.Delete(tmpPath); }} catch (Exception) {{ }}
                throw;
            }}
        }}
    }}

    internal sealed class SetupWizardForm : Form
    {{
        private readonly string _exePath;
        private TextBox _pathBox;
        private Button _browseBtn;
        private Label _spaceLabel;
        private CheckBox _chkPortable;
        private CheckBox _chkDesktop;
        private CheckBox _chkStartMenu;
        private CheckBox _chkSidecar;
        private CheckBox _chkDownloadModel;
        private CheckBox _chkLaunchAfter;
        private ProgressBar _progressBar;
        private Label _statusLabel;
        private TextBox _logBox;
        private Button _installBtn;
        private Button _cancelBtn;
        private volatile bool _isInstalling;
        private volatile bool _cancelRequested;
        private bool _installSucceeded;

        public SetupWizardForm(string exePath)
        {{
            _exePath = exePath;
            _isInstalling = false;
            _cancelRequested = false;
            _installSucceeded = false;

            Text = "KokertechAI v" + InstallerCore.VersionString + " — Portable & Desktop Setup";
            StartPosition = FormStartPosition.CenterScreen;
            AutoScaleDimensions = new SizeF(96F, 96F);
            AutoScaleMode = AutoScaleMode.Dpi;
            ClientSize = new Size(680, 560);
            MinimumSize = new Size(640, 520);
            BackColor = Color.FromArgb(15, 23, 42);
            ForeColor = Color.FromArgb(241, 245, 249);
            Font = new Font("Segoe UI", 9.5F, FontStyle.Regular);

            try
            {{
                Icon appIcon = Icon.ExtractAssociatedIcon(_exePath);
                if (appIcon != null) Icon = appIcon;
            }}
            catch (Exception)
            {{
            }}

            BuildLayout();
            UpdateDriveSpaceInfo();
        }}

        private void BuildLayout()
        {{
            Panel header = new Panel();
            header.Dock = DockStyle.Top;
            header.Height = 84;
            header.BackColor = Color.FromArgb(30, 41, 59);
            header.Padding = new Padding(20, 14, 20, 12);

            Label titleLbl = new Label();
            titleLbl.Text = "KokertechAI Setup Wizard";
            titleLbl.Font = new Font("Segoe UI Semibold", 16F, FontStyle.Bold);
            titleLbl.ForeColor = Color.FromArgb(56, 189, 248);
            titleLbl.AutoSize = true;
            titleLbl.Location = new Point(20, 14);

            Label subLbl = new Label();
            subLbl.Text = "v" + InstallerCore.VersionString + "  •  100% Offline AI Desktop Dashboard, 28 Plugins, Memory Vault & Piper Neural Voices";
            subLbl.Font = new Font("Segoe UI", 9F, FontStyle.Regular);
            subLbl.ForeColor = Color.FromArgb(148, 163, 184);
            subLbl.AutoSize = true;
            subLbl.Location = new Point(22, 50);

            header.Controls.Add(titleLbl);
            header.Controls.Add(subLbl);

            Panel footerPanel = new Panel();
            footerPanel.Dock = DockStyle.Bottom;
            footerPanel.Height = 58;
            footerPanel.BackColor = Color.FromArgb(30, 41, 59);
            footerPanel.Padding = new Padding(20, 10, 20, 10);

            _installBtn = new Button();
            _installBtn.Text = "Install KokertechAI";
            _installBtn.Size = new Size(180, 36);
            _installBtn.Anchor = AnchorStyles.Top | AnchorStyles.Right;
            _installBtn.Location = new Point(footerPanel.ClientSize.Width - 310, 11);
            _installBtn.BackColor = Color.FromArgb(16, 185, 129);
            _installBtn.ForeColor = Color.FromArgb(15, 23, 42);
            _installBtn.FlatStyle = FlatStyle.Flat;
            _installBtn.FlatAppearance.BorderSize = 0;
            _installBtn.Font = new Font("Segoe UI Semibold", 10F, FontStyle.Bold);
            _installBtn.Cursor = Cursors.Hand;
            _installBtn.Click += OnInstallClicked;

            _cancelBtn = new Button();
            _cancelBtn.Text = "Close";
            _cancelBtn.Size = new Size(110, 36);
            _cancelBtn.Anchor = AnchorStyles.Top | AnchorStyles.Right;
            _cancelBtn.Location = new Point(footerPanel.ClientSize.Width - 120, 11);
            _cancelBtn.BackColor = Color.FromArgb(51, 65, 85);
            _cancelBtn.ForeColor = Color.FromArgb(226, 232, 240);
            _cancelBtn.FlatStyle = FlatStyle.Flat;
            _cancelBtn.FlatAppearance.BorderSize = 0;
            _cancelBtn.Cursor = Cursors.Hand;
            _cancelBtn.Click += OnCancelClicked;

            footerPanel.Controls.Add(_installBtn);
            footerPanel.Controls.Add(_cancelBtn);

            Panel body = new Panel();
            body.Dock = DockStyle.Fill;
            body.Padding = new Padding(22, 16, 22, 12);

            Label destHdr = new Label();
            destHdr.Text = "Installation Folder (installs to any USB, external, or local drive):";
            destHdr.Font = new Font("Segoe UI Semibold", 9.5F, FontStyle.Bold);
            destHdr.AutoSize = true;
            destHdr.Location = new Point(22, 14);

            _pathBox = new TextBox();
            _pathBox.Text = InstallerCore.GetDefaultTargetDir(_exePath);
            _pathBox.Location = new Point(22, 38);
            _pathBox.Size = new Size(528, 28);
            _pathBox.Anchor = AnchorStyles.Top | AnchorStyles.Left | AnchorStyles.Right;
            _pathBox.BackColor = Color.FromArgb(30, 41, 59);
            _pathBox.ForeColor = Color.FromArgb(248, 250, 252);
            _pathBox.BorderStyle = BorderStyle.FixedSingle;
            _pathBox.TextChanged += delegate {{ UpdateDriveSpaceInfo(); }};

            _browseBtn = new Button();
            _browseBtn.Text = "Browse...";
            _browseBtn.Location = new Point(558, 36);
            _browseBtn.Size = new Size(100, 28);
            _browseBtn.Anchor = AnchorStyles.Top | AnchorStyles.Right;
            _browseBtn.BackColor = Color.FromArgb(51, 65, 85);
            _browseBtn.ForeColor = Color.FromArgb(241, 245, 249);
            _browseBtn.FlatStyle = FlatStyle.Flat;
            _browseBtn.FlatAppearance.BorderSize = 0;
            _browseBtn.Click += OnBrowseClicked;

            _spaceLabel = new Label();
            _spaceLabel.AutoSize = true;
            _spaceLabel.Location = new Point(22, 69);
            _spaceLabel.ForeColor = Color.FromArgb(148, 163, 184);

            _chkPortable = CreateOption("Portable Mode (.portable) — keep all settings, SQLite vault & models on target drive", 102, true);
            _chkDesktop = CreateOption("Create Desktop Shortcut", 130, true);
            _chkStartMenu = CreateOption("Create Start Menu Shortcut", 158, true);

            List<string> sidecars = InstallerCore.FindSidecarGgufFiles(_exePath);
            string sidecarText = sidecars.Count > 0
                ? string.Format("Copy {{0}} sidecar .gguf model(s) detected next to this installer", sidecars.Count)
                : "Copy sidecar .gguf models (none detected next to installer)";
            _chkSidecar = CreateOption(sidecarText, 186, sidecars.Count > 0);
            _chkSidecar.Enabled = sidecars.Count > 0;

            _chkDownloadModel = CreateOption("Download Starter GGUF Model (Qwen 2.5 0.5B — 468 MB, requires internet)", 214, false);
            _chkLaunchAfter = CreateOption("Launch KokertechAI when installation finishes", 242, true);

            _statusLabel = new Label();
            _statusLabel.Text = "Ready to install.";
            _statusLabel.AutoSize = false;
            _statusLabel.Location = new Point(22, 276);
            _statusLabel.Size = new Size(636, 22);
            _statusLabel.Anchor = AnchorStyles.Top | AnchorStyles.Left | AnchorStyles.Right;
            _statusLabel.ForeColor = Color.FromArgb(56, 189, 248);

            _progressBar = new ProgressBar();
            _progressBar.Minimum = 0;
            _progressBar.Maximum = 1000;
            _progressBar.Value = 0;
            _progressBar.Location = new Point(22, 302);
            _progressBar.Size = new Size(636, 20);
            _progressBar.Anchor = AnchorStyles.Top | AnchorStyles.Left | AnchorStyles.Right;

            _logBox = new TextBox();
            _logBox.Multiline = true;
            _logBox.ReadOnly = true;
            _logBox.ScrollBars = ScrollBars.Vertical;
            _logBox.Location = new Point(22, 330);
            _logBox.Size = new Size(636, 74);
            _logBox.Anchor = AnchorStyles.Top | AnchorStyles.Bottom | AnchorStyles.Left | AnchorStyles.Right;
            _logBox.BackColor = Color.FromArgb(2, 6, 23);
            _logBox.ForeColor = Color.FromArgb(167, 243, 208);
            _logBox.BorderStyle = BorderStyle.FixedSingle;
            _logBox.Font = new Font("Consolas", 8.5F, FontStyle.Regular);
            _logBox.Text = "Installer source: " + _exePath + Environment.NewLine;

            body.Controls.Add(destHdr);
            body.Controls.Add(_pathBox);
            body.Controls.Add(_browseBtn);
            body.Controls.Add(_spaceLabel);
            body.Controls.Add(_chkPortable);
            body.Controls.Add(_chkDesktop);
            body.Controls.Add(_chkStartMenu);
            body.Controls.Add(_chkSidecar);
            body.Controls.Add(_chkDownloadModel);
            body.Controls.Add(_chkLaunchAfter);
            body.Controls.Add(_statusLabel);
            body.Controls.Add(_progressBar);
            body.Controls.Add(_logBox);

            Controls.Add(body);
            Controls.Add(footerPanel);
            Controls.Add(header);
        }}

        private CheckBox CreateOption(string text, int y, bool isChecked)
        {{
            CheckBox cb = new CheckBox();
            cb.Text = text;
            cb.Checked = isChecked;
            cb.AutoSize = true;
            cb.Location = new Point(24, y);
            cb.ForeColor = Color.FromArgb(226, 232, 240);
            return cb;
        }}

        private void UpdateDriveSpaceInfo()
        {{
            try
            {{
                string root = Path.GetPathRoot(Path.GetFullPath(_pathBox.Text.Trim()));
                if (!string.IsNullOrEmpty(root))
                {{
                    DriveInfo di = new DriveInfo(root);
                    if (di.IsReady)
                    {{
                        double freeGb = di.AvailableFreeSpace / (1024.0 * 1024.0 * 1024.0);
                        double reqGb = InstallerCore.RequiredMegabytes / 1024.0;
                        _spaceLabel.Text = string.Format(
                            "Required space: ~{{0:0.00}} GB   |   Available on {{1}}: {{2:0.00}} GB",
                            reqGb,
                            root,
                            freeGb
                        );
                        _spaceLabel.ForeColor = (di.AvailableFreeSpace < InstallerCore.RequiredMegabytes * 1024L * 1024L)
                            ? Color.FromArgb(248, 113, 113)
                            : Color.FromArgb(148, 163, 184);
                        return;
                    }}
                }}
            }}
            catch (Exception)
            {{
            }}
            _spaceLabel.Text = string.Format("Required space: ~{{0:0.00}} GB", InstallerCore.RequiredMegabytes / 1024.0);
        }}

        private void OnBrowseClicked(object sender, EventArgs e)
        {{
            using (FolderBrowserDialog dlg = new FolderBrowserDialog())
            {{
                dlg.Description = "Choose any drive or folder where KokertechAI should be installed:";
                dlg.SelectedPath = _pathBox.Text;
                if (dlg.ShowDialog(this) == DialogResult.OK && !string.IsNullOrEmpty(dlg.SelectedPath))
                {{
                    string picked = dlg.SelectedPath.Trim();
                    string leaf = Path.GetFileName(picked.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar));
                    if (string.IsNullOrEmpty(leaf) || !leaf.Equals("KokertechAI", StringComparison.OrdinalIgnoreCase))
                        picked = Path.Combine(picked, "KokertechAI");
                    _pathBox.Text = picked;
                }}
            }}
        }}

        private void AppendLog(string line)
        {{
            if (InvokeRequired)
            {{
                BeginInvoke((MethodInvoker)delegate {{ AppendLog(line); }});
                return;
            }}
            _logBox.AppendText("[" + DateTime.Now.ToString("HH:mm:ss") + "] " + line + Environment.NewLine);
        }}

        private void SetProgress(int permille, string status)
        {{
            if (InvokeRequired)
            {{
                BeginInvoke((MethodInvoker)delegate {{ SetProgress(permille, status); }});
                return;
            }}
            if (permille < 0) permille = 0;
            if (permille > 1000) permille = 1000;
            _progressBar.Value = permille;
            _statusLabel.Text = status;
        }}

        private void OnInstallClicked(object sender, EventArgs e)
        {{
            if (_installSucceeded)
            {{
                LaunchInstalledApp(_pathBox.Text.Trim());
                Close();
                return;
            }}

            string targetDir = _pathBox.Text.Trim();
            if (string.IsNullOrEmpty(targetDir))
            {{
                MessageBox.Show(this, "Please select a valid installation directory.", "KokertechAI Setup", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return;
            }}

            _isInstalling = true;
            _cancelRequested = false;
            _installBtn.Enabled = false;
            _browseBtn.Enabled = false;
            _pathBox.ReadOnly = true;
            _chkPortable.Enabled = false;
            _chkDesktop.Enabled = false;
            _chkStartMenu.Enabled = false;
            _chkSidecar.Enabled = false;
            _chkDownloadModel.Enabled = false;
            _cancelBtn.Text = "Cancel";

            bool portable = _chkPortable.Checked;
            bool desktop = _chkDesktop.Checked;
            bool startMenu = _chkStartMenu.Checked;
            bool sidecar = _chkSidecar.Checked;
            bool download = _chkDownloadModel.Checked;

            Thread worker = new Thread(delegate()
            {{
                try
                {{
                    InstallerCore.RunInstall(
                        _exePath,
                        targetDir,
                        portable,
                        desktop,
                        startMenu,
                        sidecar,
                        download,
                        delegate {{ return _cancelRequested; }},
                        SetProgress,
                        AppendLog
                    );
                    BeginInvoke((MethodInvoker)delegate
                    {{
                        _isInstalling = false;
                        _installSucceeded = true;
                        _cancelBtn.Text = "Finish";
                        _installBtn.Text = "Launch KokertechAI";
                        _installBtn.Enabled = true;
                        if (_chkLaunchAfter.Checked)
                        {{
                            LaunchInstalledApp(targetDir);
                            Close();
                        }}
                    }});
                }}
                catch (OperationCanceledException cex)
                {{
                    BeginInvoke((MethodInvoker)delegate
                    {{
                        _isInstalling = false;
                        _statusLabel.Text = cex.Message;
                        AppendLog(cex.Message);
                        ResetControlsAfterAbort();
                    }});
                }}
                catch (Exception ex)
                {{
                    BeginInvoke((MethodInvoker)delegate
                    {{
                        _isInstalling = false;
                        _statusLabel.Text = "Installation failed: " + ex.Message;
                        AppendLog("ERROR: " + ex.Message);
                        ResetControlsAfterAbort();
                        MessageBox.Show(this, ex.Message, "KokertechAI Setup Error", MessageBoxButtons.OK, MessageBoxIcon.Error);
                    }});
                }}
            }});
            worker.IsBackground = true;
            worker.Start();
        }}

        private void ResetControlsAfterAbort()
        {{
            _installBtn.Enabled = true;
            _browseBtn.Enabled = true;
            _pathBox.ReadOnly = false;
            _chkPortable.Enabled = true;
            _chkDesktop.Enabled = true;
            _chkStartMenu.Enabled = true;
            _chkDownloadModel.Enabled = true;
            _cancelBtn.Text = "Close";
        }}

        private void LaunchInstalledApp(string targetDir)
        {{
            try
            {{
                string appExe = Path.Combine(Path.GetFullPath(targetDir), "KokertechAI.exe");
                if (File.Exists(appExe))
                {{
                    ProcessStartInfo psi = new ProcessStartInfo(appExe);
                    psi.WorkingDirectory = Path.GetFullPath(targetDir);
                    psi.UseShellExecute = true;
                    Process.Start(psi);
                }}
            }}
            catch (Exception ex)
            {{
                MessageBox.Show(this, "Installed cleanly, but could not auto-launch KokertechAI.exe: " + ex.Message, "Launch Warning", MessageBoxButtons.OK, MessageBoxIcon.Warning);
            }}
        }}

        private void OnCancelClicked(object sender, EventArgs e)
        {{
            if (_isInstalling)
            {{
                _cancelRequested = true;
                _cancelBtn.Enabled = false;
                _statusLabel.Text = "Cancelling installation...";
                return;
            }}
            Close();
        }}

        protected override void OnFormClosing(FormClosingEventArgs e)
        {{
            if (_isInstalling && !_cancelRequested)
            {{
                _cancelRequested = true;
                e.Cancel = true;
                return;
            }}
            base.OnFormClosing(e);
        }}
    }}

    internal static class Program
    {{
        [DllImport("user32.dll")]
        private static extern bool SetProcessDPIAware();

        [STAThread]
        public static int Main(string[] args)
        {{
            string exePath = Application.ExecutablePath;
            bool silent = false;
            bool verifyOnly = false;
            bool portable = true;
            bool shortcuts = true;
            string customDir = null;

            for (int i = 0; i < args.Length; i++)
            {{
                string a = args[i] ?? "";
                if (a.Equals("--silent", StringComparison.OrdinalIgnoreCase) || a.Equals("/S", StringComparison.OrdinalIgnoreCase))
                    silent = true;
                else if (a.Equals("--verify-footer", StringComparison.OrdinalIgnoreCase))
                    verifyOnly = true;
                else if (a.Equals("--no-portable", StringComparison.OrdinalIgnoreCase))
                    portable = false;
                else if (a.Equals("--no-shortcuts", StringComparison.OrdinalIgnoreCase))
                    shortcuts = false;
                else if (a.StartsWith("--dir=", StringComparison.OrdinalIgnoreCase))
                    customDir = a.Substring(6).Trim('"');
                else if (a.Equals("--dir", StringComparison.OrdinalIgnoreCase) && i + 1 < args.Length)
                {{
                    customDir = args[i + 1].Trim('"');
                    i++;
                }}
            }}

            if (verifyOnly)
            {{
                try
                {{
                    PayloadFooter f = InstallerCore.ReadFooter(exePath);
                    return (f.EntryCount > 0 && f.ZipLength > 0) ? 0 : 2;
                }}
                catch (Exception)
                {{
                    return 2;
                }}
            }}

            if (silent)
            {{
                string target = string.IsNullOrEmpty(customDir)
                    ? InstallerCore.GetDefaultTargetDir(exePath)
                    : customDir;
                try
                {{
                    InstallerCore.RunInstall(
                        exePath,
                        target,
                        portable,
                        shortcuts,
                        shortcuts,
                        true,
                        false,
                        null,
                        delegate(int p, string s) {{ }},
                        delegate(string msg) {{ }}
                    );
                    return 0;
                }}
                catch (Exception ex)
                {{
                    try
                    {{
                        Directory.CreateDirectory(target);
                        File.WriteAllText(Path.Combine(target, "install_error.log"), ex.ToString(), Encoding.UTF8);
                    }}
                    catch (Exception)
                    {{
                    }}
                    return 1;
                }}
            }}

            try {{ SetProcessDPIAware(); }} catch (Exception) {{ }}
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new SetupWizardForm(exePath));
            return 0;
        }}
    }}
}}
'''


def compile_installer_stub(
    csc_path: str,
    cs_source: str,
    stub_exe_path: str,
    icon_path: Optional[str] = None,
) -> int:
    """Compile the C# WinForms Setup Wizard stub via csc.exe."""
    work_dir = os.path.dirname(os.path.abspath(stub_exe_path))
    os.makedirs(work_dir, exist_ok=True)
    cs_path = os.path.join(work_dir, "KokertechSetup.cs")
    with open(cs_path, "w", encoding="utf-8-sig") as f:
        f.write(cs_source)

    cmd = [
        csc_path,
        "/nologo",
        "/target:winexe",
        "/optimize+",
        "/platform:anycpu",
        f"/out:{stub_exe_path}",
        "/r:System.dll",
        "/r:System.Core.dll",
        "/r:System.Drawing.dll",
        "/r:System.Windows.Forms.dll",
        "/r:System.IO.Compression.dll",
    ]
    if icon_path and os.path.isfile(icon_path):
        cmd.append(f"/win32icon:{icon_path}")
    cmd.append(cs_path)

    proc = subprocess.run(  # noqa: S603
        cmd,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        print("[!] ERROR: csc.exe compilation failed:")
        if proc.stdout:
            print(proc.stdout)
        if proc.stderr:
            print(proc.stderr)
        return proc.returncode or 1
    return 0


class _ZeroBasedStreamWriter:
    """Wrap an append stream so zipfile records 0-based internal header offsets."""

    def __init__(self, fp, base_offset: int) -> None:
        self._fp = fp
        self._base = base_offset

    def write(self, data: bytes) -> int:
        return self._fp.write(data)

    def tell(self) -> int:
        return self._fp.tell() - self._base

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        if whence == os.SEEK_SET:
            return self._fp.seek(self._base + offset, os.SEEK_SET) - self._base
        return self._fp.seek(offset, whence) - self._base

    def flush(self) -> None:
        self._fp.flush()


def append_zip64_payload(
    stub_exe_path: str,
    output_exe_path: str,
    file_entries: Iterable[Tuple[str, str]],
    helper_scripts: dict[str, str],
    compresslevel: int = 6,
) -> Tuple[int, int, int]:
    """Assemble `[stub.exe][zip64_payload][32B_footer]` into `output_exe_path` atomically."""
    os.makedirs(os.path.dirname(os.path.abspath(output_exe_path)), exist_ok=True)
    tmp_out = output_exe_path + ".building"
    entries_list = list(file_entries)
    total_items = len(entries_list) + len(helper_scripts)

    try:
        shutil.copy2(stub_exe_path, tmp_out)
        zip_offset = os.path.getsize(tmp_out)

        written = 0
        start_t = time.time()
        with open(tmp_out, "r+b") as raw_out:
            raw_out.seek(zip_offset, os.SEEK_SET)
            zb_out = _ZeroBasedStreamWriter(raw_out, zip_offset)
            with zipfile.ZipFile(
                zb_out,  # type: ignore[arg-type]
                mode="w",
                compression=zipfile.ZIP_DEFLATED,
                allowZip64=True,
                compresslevel=compresslevel,
            ) as zf:
                for src_path, arc_rel in entries_list:
                    zf.write(src_path, arcname=arc_rel)
                    written += 1
                    if written % 100 == 0 or written == len(entries_list):
                        elapsed = max(0.1, time.time() - start_t)
                        pct = written * 100.0 / max(1, total_items)
                        print(
                            f"  [Pack {pct:5.1f}%] {written}/{total_items} files ({elapsed:4.1f}s) — {arc_rel[:60]}"
                        )

                for script_name, script_body in sorted(helper_scripts.items()):
                    zf.writestr(script_name, script_body.encode("utf-8"))
                    written += 1

        after_zip = os.path.getsize(tmp_out)
        zip_length = after_zip - zip_offset
        final_size = after_zip + TRAILER_SIZE
        if final_size >= MAX_WINDOWS_EXE_BYTES:
            raise ValueError(
                f"Generated installer ({final_size} bytes) exceeds Windows 4 GiB PE executable limit."
            )

        trailer = build_trailer_bytes(
            zip_offset=zip_offset,
            zip_length=zip_length,
            entry_count=written,
        )
        with open(tmp_out, "ab") as raw_out:
            raw_out.write(trailer)

        if os.path.exists(output_exe_path):
            os.remove(output_exe_path)
        os.replace(tmp_out, output_exe_path)
        return zip_offset, zip_length, written
    except (OSError, ValueError, zipfile.BadZipFile):
        if os.path.exists(tmp_out):
            try:
                os.remove(tmp_out)
            except OSError as cleanup_err:
                print(f"[!] Warning: could not remove temp artifact {tmp_out}: {cleanup_err}")
        raise


def _smoke_boot_installed_exe(install_dir: str, timeout_s: float = 60.0) -> int:
    """Boot the freshly installed KokertechAI.exe headlessly and verify KOKERTECH_SMOKE_OK."""
    exe_path = os.path.join(install_dir, "KokertechAI.exe")
    for root, _, files in os.walk(install_dir):
        for fname in files:
            if fname.endswith((".pyc", ".pyo")):
                print(f"[!] INSTALLER SMOKE FAILED: stray bytecode file {os.path.join(root, fname)}")
                return 1

    smoke_ws = tempfile.mkdtemp(prefix="kt_inst_boot_")
    proc = None
    try:
        with open(os.path.join(smoke_ws, "app_settings.json"), "w", encoding="utf-8") as sf:
            json.dump({"onboarding_complete": True}, sf)

        env = dict(os.environ)
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["KOKERTECH_MOCK_MODE"] = "1"
        env["KOKERTECH_WORKSPACE_DIR"] = smoke_ws

        proc = subprocess.Popen(  # noqa: S603
            [exe_path, "--smoke-check"],
            cwd=install_dir,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            stdout, stderr = proc.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            print(f"[!] INSTALLER SMOKE FAILED: {exe_path} --smoke-check timed out after {timeout_s}s")
            return 1

        if proc.returncode != 0 or "KOKERTECH_SMOKE_OK" not in (stdout or ""):
            print(f"[!] INSTALLER SMOKE FAILED: exit={proc.returncode}, stdout={stdout!r}, stderr={stderr[-1000:]!r}")
            return 1

        print("[OK] Installed KokertechAI.exe headless boot verified (KOKERTECH_SMOKE_OK).")
        return 0
    finally:
        if proc is not None and proc.poll() is None:
            proc.kill()
        shutil.rmtree(smoke_ws, ignore_errors=True)


def smoke_test_installer(installer_exe_path: str, timeout_s: float = 240.0) -> int:
    """Verify `KokertechAI_Setup.exe` footer, silent extraction to a temp folder, and app boot."""
    if not os.path.isfile(installer_exe_path):
        print(f"[!] INSTALLER SMOKE FAILED: missing {installer_exe_path}")
        return 1

    # 1. Verify trailer signature via Python AND compiled stub `--verify-footer`
    with open(installer_exe_path, "rb") as f:
        f.seek(-TRAILER_SIZE, os.SEEK_END)
        zip_offset, zip_length, entry_count = parse_trailer_bytes(f.read(TRAILER_SIZE))
    print(
        f"[OK] Verified KTSETUP1 trailer (offset={zip_offset}, zip_mb={zip_length / (1024 * 1024):.1f}, entries={entry_count})"
    )

    verify_proc = subprocess.run(  # noqa: S603
        [installer_exe_path, "--verify-footer"],
        capture_output=True,
        text=True,
        timeout=30.0,
        check=False,
    )
    if verify_proc.returncode != 0:
        print(f"[!] INSTALLER SMOKE FAILED: --verify-footer exited {verify_proc.returncode}")
        return 1

    # 2. Perform real headless install into an isolated temp directory (no user shortcuts touched)
    temp_target = tempfile.mkdtemp(prefix="kt_setup_smoke_")
    install_dir = os.path.join(temp_target, "KokertechAI")
    try:
        print(f"[..] Running end-to-end silent install into {install_dir} ...")
        inst_proc = subprocess.run(  # noqa: S603
            [installer_exe_path, "--silent", f"--dir={install_dir}", "--no-shortcuts"],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
        if inst_proc.returncode != 0:
            err_log = os.path.join(install_dir, "install_error.log")
            detail = ""
            if os.path.isfile(err_log):
                with open(err_log, "r", encoding="utf-8", errors="replace") as ef:
                    detail = ef.read()
            print(f"[!] INSTALLER SMOKE FAILED: silent install exited {inst_proc.returncode}\n{detail}")
            return 1

        for expected_rel in (
            "KokertechAI.exe",
            ".portable",
            "install_manifest.json",
            "Download_Starter_Model.ps1",
            "Download_Starter_Model.cmd",
            os.path.join("models", "README.txt"),
            os.path.join("_internal", "plugins"),
            os.path.join("_internal", "assets"),
        ):
            full_check = os.path.join(install_dir, expected_rel)
            if not os.path.exists(full_check):
                print(f"[!] INSTALLER SMOKE FAILED: missing installed artifact {full_check}")
                return 1

        # 3. Run the freshly installed `KokertechAI.exe --smoke-check`
        app_rc = _smoke_boot_installed_exe(install_dir, timeout_s=60.0)
        if app_rc != 0:
            return app_rc

        print(f"[OK] End-to-end installer smoke test PASSED ({installer_exe_path}).")
        return 0
    finally:
        shutil.rmtree(temp_target, ignore_errors=True)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build portable single-file KokertechAI_Setup.exe Windows installer"
    )
    parser.add_argument(
        "--output",
        default=os.path.join(WORKSPACE_DIR, "dist", "KokertechAI_Setup.exe"),
        help="Output path for the single-file Setup Wizard .exe (default: dist/KokertechAI_Setup.exe)",
    )
    parser.add_argument(
        "--dist-dir",
        default=os.path.join(WORKSPACE_DIR, "dist", "KokertechAI"),
        help="Source PyInstaller --onedir bundle directory (default: dist/KokertechAI)",
    )
    parser.add_argument(
        "--rebuild-app",
        action="store_true",
        help="Rebuild dist/KokertechAI via scripts/build_exe.py before creating installer",
    )
    parser.add_argument(
        "--no-voices",
        action="store_true",
        help="Omit Piper ONNX neural TTS voice models from installer payload",
    )
    parser.add_argument(
        "--smoke-test",
        action="store_true",
        help="Run end-to-end silent install + boot smoke test on existing output .exe without rebuilding",
    )
    parser.add_argument(
        "--skip-smoke-test",
        action="store_true",
        help="Skip post-build silent extraction + boot verification",
    )
    args = parser.parse_args(argv)

    output_exe = os.path.abspath(args.output)
    dist_app_dir = os.path.abspath(args.dist_dir)

    if args.smoke_test:
        return smoke_test_installer(output_exe)

    if args.rebuild_app or not os.path.isfile(os.path.join(dist_app_dir, "KokertechAI.exe")):
        print("[..] Building fresh frozen application bundle via scripts/build_exe.py ...")
        rc = subprocess.call(  # noqa: S603
            [sys.executable, os.path.join(WORKSPACE_DIR, "scripts", "build_exe.py"), "--onedir"],
            cwd=WORKSPACE_DIR,
        )
        if rc != 0:
            print(f"[!] Aborting installer build: build_exe.py exited with {rc}")
            return rc

    csc_path = find_csc_compiler()
    if not csc_path:
        print("[!] ERROR: Windows .NET C# compiler (csc.exe) not found.")
        return 1

    _, version_str = get_project_version(WORKSPACE_DIR)
    entries = collect_payload_entries(
        workspace_dir=WORKSPACE_DIR,
        dist_app_dir=dist_app_dir,
        include_voices=not args.no_voices,
        include_lp_dlls=True,
    )
    uncompressed_bytes = sum(os.path.getsize(src) for src, _ in entries)
    helper_scripts = generate_helper_scripts()

    print("=" * 68)
    print(f"  KokertechAI v{version_str} — Single-File Portable Setup Builder")
    print("=" * 68)
    print(f"Source bundle : {dist_app_dir}")
    print(f"Payload files : {len(entries)} files ({uncompressed_bytes / (1024 * 1024):.1f} MB uncompressed)")
    print(f"C# compiler   : {csc_path}")
    print(f"Target output : {output_exe}")
    print("-" * 68)

    stub_dir = os.path.join(WORKSPACE_DIR, "build", "installer_stub")
    stub_exe = os.path.join(stub_dir, "KokertechSetupStub.exe")
    icon_path = os.path.join(WORKSPACE_DIR, "kokertech.ico")

    cs_source = generate_csharp_installer_source(
        version_str=version_str,
        uncompressed_bytes=uncompressed_bytes,
    )
    rc = compile_installer_stub(
        csc_path=csc_path,
        cs_source=cs_source,
        stub_exe_path=stub_exe,
        icon_path=icon_path,
    )
    if rc != 0:
        return rc
    print(f"[OK] Compiled native High-DPI Setup Wizard stub ({os.path.getsize(stub_exe) // 1024} KB).")

    zip_offset, zip_length, total_packed = append_zip64_payload(
        stub_exe_path=stub_exe,
        output_exe_path=output_exe,
        file_entries=entries,
        helper_scripts=helper_scripts,
    )
    total_mb = os.path.getsize(output_exe) / (1024.0 * 1024.0)
    print(
        f"[OK] Packed {total_packed} entries into {output_exe} "
        f"({total_mb:.1f} MB total, payload offset={zip_offset}, zip={zip_length // (1024 * 1024)} MB)."
    )

    if not args.skip_smoke_test:
        smoke_rc = smoke_test_installer(output_exe)
        if smoke_rc != 0:
            return smoke_rc

    print("\n" + "=" * 68)
    print("INSTALLER BUILD SUCCESSFUL!")
    print(f"Ready to copy to any drive: {output_exe} ({total_mb:.1f} MB)")
    print("=" * 68)
    return 0


if __name__ == "__main__":
    sys.exit(main())
