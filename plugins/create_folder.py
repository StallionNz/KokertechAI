import os

from config import WORKSPACE_DIR, is_within_workspace

PLUGIN_METADATA = {
    "name": "Create Folder",
    "description": "Creates a new folder/directory within the workspace boundary",
    "version": "1.0.0",
    "tags": ["filesystem", "workspace", "directory"],
    "author": "KokertechAI",
    "requires": [],
    "permissions": ['fs_write']
}

COMMAND_NAME = "CREATE_FOLDER"
SCHEMA = {
    "action": "CREATE_FOLDER",
    "path": "<folder name or relative path>"
}

def execute(intent_json):
    target = intent_json.get("path")
    if not target: 
        return "❌ Missing 'path' parameter."
    
    clean_target = str(target).strip().lstrip("\\/")
    if not clean_target or clean_target == ".":
        return "❌ Security Exception: Cannot target workspace root."

    full_path = os.path.abspath(os.path.join(WORKSPACE_DIR, clean_target))
    norm_root = os.path.normcase(os.path.realpath(WORKSPACE_DIR))
    if not is_within_workspace(full_path, WORKSPACE_DIR) or os.path.normcase(os.path.realpath(full_path)) == norm_root:
        return "❌ Security Exception: Path traversal attempt blocked."
        
    if os.path.exists(full_path):
        return f"⚠️ Folder already exists: {full_path}"
        
    try:
        os.makedirs(full_path, exist_ok=True)
        return f"✅ Created folder: {full_path}"
    except (OSError, ValueError, RuntimeError, TypeError) as e:
        return f"❌ Create folder error: {str(e)}"