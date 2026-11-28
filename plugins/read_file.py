import itertools
import os

from config import WORKSPACE_DIR, is_secret_workspace_path, is_within_workspace

PLUGIN_METADATA = {
    "name": "Read File",
    "description": "Reads the contents of a text file within the workspace (with line slicing and VRAM protection)",
    "version": "1.1.0",
    "tags": ["filesystem", "workspace", "read", "text"],
    "author": "KokertechAI",
    "requires": [],
    "permissions": ["fs_read"],
}

COMMAND_NAME = "READ_FILE"
SCHEMA = {
    "action": "READ_FILE",
    "path": "<relative or absolute path>",
    "start_line": "<optional 1-based integer>",
    "end_line": "<optional 1-based integer>",
}
CHAR_LIMIT = 3000
MAX_FULL_READ_BYTES = 8 * 1024 * 1024  # 8 MB; larger files must be read by line range


def execute(intent_json):
    raw_path = intent_json.get("path") or intent_json.get("filename")
    if not raw_path:
        return "❌ Missing 'path' parameter."

    start_line_raw = intent_json.get("start_line")
    end_line_raw = intent_json.get("end_line")

    if isinstance(start_line_raw, bool) or isinstance(end_line_raw, bool):
        return "❌ Invalid start_line or end_line parameter: must be an integer, not boolean."

    try:
        start_line = int(start_line_raw) if start_line_raw is not None else None
        end_line = int(end_line_raw) if end_line_raw is not None else None
    except (ValueError, TypeError):
        return "❌ Invalid start_line or end_line parameter: must be an integer."

    if start_line is not None and start_line < 1:
        start_line = 1
    if end_line is not None and end_line < 1:
        return "❌ Invalid line range: end_line must be greater than or equal to 1."
    if start_line is not None and end_line is not None and end_line < start_line:
        return f"❌ Invalid line range: start_line ({start_line}) cannot be greater than end_line ({end_line})."

    # Strip leading slashes to prevent absolute path override hacks
    raw_stem = os.path.splitext(os.path.basename(str(raw_path).rstrip("\\/")))[0].upper()
    full_path = os.path.realpath(os.path.abspath(os.path.join(WORKSPACE_DIR, str(raw_path).lstrip("\\/"))))
    full_stem = os.path.splitext(os.path.basename(full_path))[0].upper()
    _reserved_devices = {
        "CON", "PRN", "AUX", "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
    if raw_stem in _reserved_devices or full_stem in _reserved_devices:
        return "❌ Security Exception: Target path is a reserved Windows device name."

    # Critical Security Gate: Prevent path traversal (e.g., ../../../Windows/System32)
    if not is_within_workspace(full_path, WORKSPACE_DIR):
        return "❌ Security Exception: Target path is outside the strictly enforced workspace."

    if is_secret_workspace_path(full_path, WORKSPACE_DIR):
        return f"❌ Security Exception: Reading secret or sensitive configuration path '{raw_path}' is forbidden."

    if not os.path.exists(full_path):
        return f"❌ File not found: {full_path}"

    # Never slurp an arbitrarily large file (e.g. a multi-GB model) into memory
    # just to discard all but CHAR_LIMIT characters. Line slicing streams, so it
    # stays available as the escape hatch for oversized files.
    if start_line is None and end_line is None:
        try:
            size_bytes = os.path.getsize(full_path)
        except OSError as e:
            return f"❌ Read error: {str(e)}"
        if size_bytes > MAX_FULL_READ_BYTES:
            return (
                f"❌ File too large to read in one pass: {full_path} "
                f"({size_bytes / (1024 * 1024):.1f} MB > {MAX_FULL_READ_BYTES // (1024 * 1024)} MB). "
                "Pass start_line/end_line to read a slice."
            )

    try:
        if start_line is not None or end_line is not None:
            s_line = start_line if start_line is not None else 1
            stop = end_line if end_line is not None else None
            sliced_lines = []
            total_chars = 0
            with open(full_path, "r", encoding="utf-8") as f:
                for idx, line in enumerate(itertools.islice(f, s_line - 1, stop), start=s_line):
                    clean_line = line.rstrip("\r\n")
                    entry = f"{idx}: {clean_line}"
                    total_chars += len(entry) + 1
                    if total_chars > CHAR_LIMIT * 4:
                        sliced_lines.append("...[TRUNCATED TO PROTECT VRAM]")
                        break
                    sliced_lines.append(entry)

            end_label = str(end_line) if end_line is not None else "EOF"
            body = "\n".join(sliced_lines)
            return f"✅ Read {full_path} (lines {s_line}-{end_label}):\n{body}"

        with open(full_path, "r", encoding="utf-8") as f:
            content = f.read()

        # Hard-cap the output so we don't blow the LLM's context window
        if len(content) > CHAR_LIMIT:
            return f"✅ Read {full_path}:\n{content[:CHAR_LIMIT]}\n...[TRUNCATED TO PROTECT VRAM]"

        return f"✅ Read {full_path}:\n{content}"
    except UnicodeDecodeError:
        return f"❌ Cannot read binary or non-UTF-8 file: {full_path}"
    except (OSError, ValueError, TypeError) as e:
        return f"❌ Read error: {str(e)}"
