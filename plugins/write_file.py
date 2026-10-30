import os

from config import WORKSPACE_DIR, is_within_workspace

PLUGIN_METADATA = {
    "name": "Write File",
    "description": "Writes content to a file within the workspace (with path traversal protection)",
    "version": "1.0.0",
    "tags": ["filesystem", "workspace", "write", "create"],
    "author": "KokertechAI",
    "requires": [],
    "permissions": ['fs_write']
}

COMMAND_NAME = "WRITE_FILE"
SCHEMA = {
    "action": "WRITE_FILE",
    "path": "<relative or absolute path>",
    "content": "<exact text or code to write>"
}

def execute(intent_json):
    raw_path = intent_json.get("path") or intent_json.get("filename")
    content = intent_json.get("content", "")
    
    if not raw_path or not str(raw_path).strip(): 
        return "❌ Missing 'path' parameter."
    if not content:
        return "⚠️ Warning: 'content' parameter is empty. Writing a blank file."
    
    clean_path = str(raw_path).strip().lstrip("\\/")
    if not clean_path or clean_path == ".":
        return "❌ Security Exception: Target path is the workspace root itself; root write is forbidden."

    # Strip leading slashes to prevent absolute path override hacks
    full_path = os.path.abspath(os.path.join(WORKSPACE_DIR, clean_path))
    
    # Critical Security Gate: containment, not a string prefix. A sibling
    # directory whose name merely starts with the workspace name used to pass.
    norm_root = os.path.normcase(os.path.abspath(WORKSPACE_DIR))
    if not is_within_workspace(full_path, WORKSPACE_DIR) or os.path.normcase(full_path) == norm_root: 
        return "❌ Security Exception: Target path is outside the strictly enforced workspace or is the workspace root."
        
    try:
        # Automatically create parent directories if they don't exist
        os.makedirs(os.path.dirname(full_path), exist_ok=True)
        
        with open(full_path, "w", encoding="utf-8") as f:
            f.write(content)
            
        return f"✅ Successfully wrote to {full_path}"
    except (OSError, ValueError, RuntimeError, TypeError) as e:
        return f"❌ Write error: {str(e)}"
