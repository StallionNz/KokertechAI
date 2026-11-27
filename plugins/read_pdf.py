import os

from config import WORKSPACE_DIR, is_within_workspace
from logging_config import get_logger

logger = get_logger(name="ReadPDF")

PLUGIN_METADATA = {
    "name": "Read PDF",
    "description": "Extracts text from PDF files (up to 10 pages to protect VRAM)",
    "version": "1.0.0",
    "tags": ["document", "pdf", "text", "extraction"],
    "author": "KokertechAI",
    "requires": ["pypdf"],
    "permissions": ['fs_read']
}

COMMAND_NAME = "READ_PDF"
SCHEMA = {
    "action": "READ_PDF",
    "path": "<absolute or relative path to PDF>"
}
MAX_FILE_BYTES = 50 * 1024 * 1024  # 50 MB cap
MAX_PAGES = 100


def execute(intent_json):
    try:
        import pypdf
    except ImportError:
        return "❌ pypdf not installed. Run: pip install pypdf"

    raw_path = intent_json.get("path")
    if not raw_path:
        return "❌ Missing 'path'."

    full_path = os.path.abspath(os.path.join(WORKSPACE_DIR, str(raw_path).lstrip("\\/")))
    real_path = os.path.realpath(full_path)
    from config import is_secret_workspace_path

    if not is_within_workspace(full_path, WORKSPACE_DIR) or not is_within_workspace(real_path, WORKSPACE_DIR):
        return "❌ Security Exception: Target path is outside the strictly enforced workspace."
    if is_secret_workspace_path(full_path, WORKSPACE_DIR) or is_secret_workspace_path(real_path, WORKSPACE_DIR):
        return f"❌ Security Exception: Reading secret or sensitive path '{raw_path}' is forbidden."

    if not os.path.exists(full_path):
        return f"❌ File not found: {full_path}"

    try:
        file_size = os.path.getsize(full_path)
        if file_size > MAX_FILE_BYTES:
            return f"❌ PDF file too large ({file_size} bytes exceeds {MAX_FILE_BYTES} byte limit)."

        try:
            page_limit = max(1, min(int(intent_json.get("max_pages", 10)), MAX_PAGES))
        except (ValueError, TypeError):
            page_limit = 10

        text = ""
        with open(full_path, "rb") as f:
            reader = pypdf.PdfReader(f)
            for page in reader.pages[:page_limit]:
                text += (page.extract_text() or "") + "\n"

        if len(text) > 3000:
            text = text[:3000] + "\n...[TRUNCATED TO PROTECT VRAM]"

        return f"✅ Read PDF ({full_path}):\n{text}"
    except Exception as e:  # noqa: BLE001 — PDF read boundary returned to caller
        logger.warning(f"PDF read failed for {full_path}: {e}", exc_info=True)
        return f"❌ PDF read error: {str(e)}"