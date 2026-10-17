import os

from config import WORKSPACE_DIR, is_within_workspace

PLUGIN_METADATA = {
    "name": "Delete File",
    "description": "Deletes a file or directory within the workspace (with path traversal protection)",
    "version": "1.0.0",
    "tags": ["filesystem", "workspace", "delete"],
    "author": "KokertechAI",
    "requires": [],
    "permissions": ['fs_write']
}

COMMAND_NAME = "DELETE_FILE"
SCHEMA = {
    "action": "DELETE_FILE",
    "path": "<relative or absolute path to delete>"
}

def execute(intent_json):
    raw_path = intent_json.get("path")
    if not raw_path or not str(raw_path).strip(): 
        return "❌ Missing 'path' parameter."
    
    clean_path = str(raw_path).strip().lstrip("\\/")
    if not clean_path or clean_path == ".":
        return "❌ Security Exception: Target path is the workspace root itself; root deletion is forbidden."

    full_path = os.path.abspath(os.path.join(WORKSPACE_DIR, clean_path))
    
    # Security Gate: Prevent traversing out of workspace or deleting workspace root
    norm_root = os.path.normcase(os.path.abspath(WORKSPACE_DIR))
    if not is_within_workspace(full_path, WORKSPACE_DIR) or os.path.normcase(full_path) == norm_root: 
        return "❌ Security Exception: Target path is outside the strictly enforced workspace or is the workspace root."
        
    if not os.path.exists(full_path):
        return f"❌ File not found: {full_path}"
        
    try:
        if os.path.isdir(full_path):
            import shutil
            shutil.rmtree(full_path)
            return f"✅ Successfully deleted directory and contents: {full_path}"
        else:
            os.remove(full_path)
            return f"✅ Successfully deleted file: {full_path}"
    except (OSError, ValueError, RuntimeError, TypeError) as e:
        return f"❌ Delete error: {str(e)}"