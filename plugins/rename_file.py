import os

from config import WORKSPACE_DIR, is_within_workspace

PLUGIN_METADATA = {
    "name": "Rename File",
    "description": "Renames or moves a file/folder within the workspace with collision protection and optional overwrite",
    "version": "1.1.0",
    "tags": ["filesystem", "workspace", "rename", "move", "replace"],
    "author": "KokertechAI",
    "requires": [],
    "permissions": ['fs_write']
}

COMMAND_NAME = "RENAME_FILE"
SCHEMA = {
    "action": "RENAME_FILE",
    "source": "<current file/folder path>",
    "destination": "<new file/folder name or path>",
    "overwrite": "<optional boolean, default false>"
}

def execute(intent_json):
    src = intent_json.get("source")
    dst = intent_json.get("destination")
    overwrite = bool(intent_json.get("overwrite", False))
    
    if not src or not dst:
        return "❌ Missing 'source' or 'destination' parameters."
        
    clean_src = str(src).strip().lstrip("\\/")
    clean_dst = str(dst).strip().lstrip("\\/")
    if not clean_src or clean_src == "." or not clean_dst or clean_dst == ".":
        return "❌ Security Exception: Source or destination cannot be the workspace root itself."

    full_src = os.path.abspath(os.path.join(WORKSPACE_DIR, clean_src))
    full_dst = os.path.abspath(os.path.join(WORKSPACE_DIR, clean_dst))
    
    norm_root = os.path.normcase(os.path.realpath(WORKSPACE_DIR))
    if os.path.normcase(os.path.realpath(full_src)) == norm_root or os.path.normcase(os.path.realpath(full_dst)) == norm_root:
        return "❌ Security Exception: Moving or replacing the workspace root is forbidden."

    # Security Gate: Both paths must be inside the workspace
    if not is_within_workspace(full_src, WORKSPACE_DIR) or not is_within_workspace(full_dst, WORKSPACE_DIR):
        return "❌ Security Exception: Paths must be within the workspace boundary."
        
    if not os.path.exists(full_src):
        return f"❌ Source not found: {full_src}"

    if os.path.exists(full_dst) and not overwrite:
        return f"❌ Destination already exists: {full_dst}. Pass 'overwrite': true to replace."
        
    try:
        os.makedirs(os.path.dirname(full_dst), exist_ok=True)
        if overwrite:
            os.replace(full_src, full_dst)
            return f"✅ Successfully replaced {full_dst} with {full_src}"
        else:
            os.rename(full_src, full_dst)
            return f"✅ Successfully renamed to {full_dst}"
    except (OSError, ValueError, RuntimeError, TypeError) as e:
        return f"❌ Rename error: {str(e)}"
