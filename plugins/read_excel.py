import os

from config import WORKSPACE_DIR, is_secret_workspace_path, is_within_workspace
from logging_config import get_logger

logger = get_logger(name="ReadExcel")

PLUGIN_METADATA = {
    "name": "Read Excel",
    "description": "Parses .xlsx or .csv spreadsheets into markdown tables using pandas",
    "version": "1.0.0",
    "tags": ["spreadsheet", "excel", "csv", "data", "pandas"],
    "author": "KokertechAI",
    "requires": ["pandas", "openpyxl", "tabulate"],
    "permissions": ['fs_read']
}

COMMAND_NAME = "READ_EXCEL"
SCHEMA = {
    "action": "READ_EXCEL",
    "path": "<relative or absolute path to .xlsx or .csv>"
}
CHAR_LIMIT = 4000
MAX_FILE_BYTES = 50 * 1024 * 1024  # 50 MB cap
MAX_ROWS = 5000


def execute(intent_json):
    raw_path = intent_json.get("path")
    if not raw_path or not str(raw_path).strip():
        return "❌ Missing 'path' parameter."

    clean_path = str(raw_path).strip().lstrip("\\/")
    full_path = os.path.realpath(os.path.abspath(os.path.join(WORKSPACE_DIR, clean_path)))

    if not is_within_workspace(full_path, WORKSPACE_DIR):
        return "❌ Security Exception: Target path is outside the workspace."
    if is_secret_workspace_path(full_path, WORKSPACE_DIR):
        return "❌ Security Exception: Reading secret or backup workspace paths is forbidden."

    if not os.path.exists(full_path):
        return f"❌ File not found: {full_path}"
    if os.path.isdir(full_path):
        return f"❌ Target path is a directory, not a spreadsheet file: {full_path}"

    try:
        file_size = os.path.getsize(full_path)
        if file_size > MAX_FILE_BYTES:
            return f"❌ Spreadsheet file too large ({file_size} bytes exceeds {MAX_FILE_BYTES} byte limit)."
    except OSError as e:
        return f"❌ Spreadsheet size check failed: {str(e)}"

    try:
        import pandas as pd
    except ImportError:
        return "❌ 'pandas' is not installed. Run: pip install pandas openpyxl"

    try:
        try:
            row_limit = max(1, min(int(intent_json.get("max_rows", MAX_ROWS)), MAX_ROWS))
        except (ValueError, TypeError):
            row_limit = MAX_ROWS

        if full_path.lower().endswith('.csv'):
            df = pd.read_csv(full_path, nrows=row_limit)
        else:
            df = pd.read_excel(full_path, nrows=row_limit)

        # Convert to markdown for highly readable LLM ingestion
        text_data = df.to_markdown(index=False)

        if len(text_data) > CHAR_LIMIT:
            text_data = text_data[:CHAR_LIMIT] + "\n...[TRUNCATED TO PROTECT VRAM]"

        return f"✅ Parsed Spreadsheet Data ({full_path}):\n\n{text_data}"
    except Exception as e:  # noqa: BLE001 — spreadsheet parse boundary returned to caller
        logger.warning(f"Spreadsheet parse failed for {full_path}: {e}", exc_info=True)
        return f"❌ Spreadsheet parse error: {str(e)}"