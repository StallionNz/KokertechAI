import os
import shutil
import logging

from config import WORKSPACE_DIR, is_within_workspace

PLUGIN_METADATA = {
    "name": "Write File",
    "description": "Writes content to a file within the workspace (with path traversal protection, append mode, and automatic .bak backup)",
    "version": "1.1.0",
    "tags": ["filesystem", "workspace", "write", "create", "append", "backup"],
    "author": "KokertechAI",
    "requires": [],
    "permissions": ['fs_write']
}

COMMAND_NAME = "WRITE_FILE"
SCHEMA = {
    "action": "WRITE_FILE",
    "path": "<relative or absolute path>",
    "content": "<exact text or code to write>",
    "mode": "<optional 'overwrite' (default) or 'append'>",
    "backup": "<optional boolean, default true>"
}

def execute(intent_json):
    raw_path = intent_json.get("path") or intent_json.get("filename")
    content = intent_json.get("content", "")
    mode = str(intent_json.get("mode", "overwrite")).strip().lower()
    is_append = bool(intent_json.get("append", False)) or mode == "append"
    backup = intent_json.get("create_backup", intent_json.get("backup", True))
    
    if not raw_path or not str(raw_path).strip(): 
        return "❌ Missing 'path' parameter."
    if not content and not is_append:
        return "⚠️ Warning: 'content' parameter is empty. Writing a blank file."
    
    clean_path = str(raw_path).strip().lstrip("\\/")
    if not clean_path or clean_path == ".":
        return "❌ Security Exception: Target path is the workspace root itself; root write is forbidden."

    # Strip leading slashes to prevent absolute path override hacks
    full_path = os.path.abspath(os.path.join(WORKSPACE_DIR, clean_path))
    
    # Critical Security Gate: containment, not a string prefix.
    norm_root = os.path.normcase(os.path.realpath(WORKSPACE_DIR))
    if not is_within_workspace(full_path, WORKSPACE_DIR) or os.path.normcase(os.path.realpath(full_path)) == norm_root: 
        return "❌ Security Exception: Target path is outside the strictly enforced workspace or is the workspace root."
        
    try:
        # Automatically create parent directories if they don't exist
        os.makedirs(os.path.dirname(full_path), exist_ok=True)
        
        backup_created = False
        if not is_append and backup and os.path.isfile(full_path):
            try:
                shutil.copy2(full_path, full_path + ".bak")
                backup_created = True
            except (OSError, RuntimeError) as err:
                logging.getLogger("WriteFilePlugin").debug(f"Backup copy skipped: {err}")

        file_mode = "a" if is_append else "w"
        with open(full_path, file_mode, encoding="utf-8") as f:
            f.write(content)
            
        action_verb = "appended to" if is_append else "wrote to"
        backup_note = f" (backup saved to {full_path}.bak)" if backup_created else ""
        return f"✅ Successfully {action_verb} {full_path}{backup_note}"
    except (OSError, ValueError, RuntimeError, TypeError) as e:
        return f"❌ Write error: {str(e)}"
