import os
import shutil
import time

from config import (
    WORKSPACE_DIR,
    is_protected_workspace_path,
    is_secret_workspace_path,
    is_within_workspace,
)

PLUGIN_METADATA = {
    "name": "Delete File",
    "description": "Deletes a file or directory within the workspace with path traversal protection and optional soft delete / trash",
    "version": "1.2.0",
    "tags": ["filesystem", "workspace", "delete", "trash", "recycle"],
    "author": "KokertechAI",
    "requires": [],
    "permissions": ['fs_write']
}

COMMAND_NAME = "DELETE_FILE"
SCHEMA = {
    "action": "DELETE_FILE",
    "path": "<relative or absolute path to delete>",
    "soft_delete": "<optional boolean, default true: moves to trash instead of permanent deletion>",
    "permanent": "<optional boolean, default false: forces irreversible deletion>"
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
    norm_root = os.path.normcase(os.path.realpath(WORKSPACE_DIR))
    if not is_within_workspace(full_path, WORKSPACE_DIR) or os.path.normcase(os.path.realpath(full_path)) == norm_root: 
        return "❌ Security Exception: Target path is outside the strictly enforced workspace or is the workspace root."

    real_path = os.path.realpath(full_path)
    if is_protected_workspace_path(full_path, WORKSPACE_DIR) or is_protected_workspace_path(real_path, WORKSPACE_DIR):
        return f"❌ Security Exception: Deleting protected configuration or executable path '{clean_path}' is forbidden."

    if is_secret_workspace_path(full_path, WORKSPACE_DIR) or is_secret_workspace_path(real_path, WORKSPACE_DIR):
        return f"❌ Security Exception: Deleting secret, database, or backup path '{clean_path}' is forbidden."
        
    if not os.path.exists(full_path):
        return f"❌ File not found: {full_path}"

    def _as_bool(val, default=False):
        if isinstance(val, bool):
            return val
        if isinstance(val, (int, float)):
            return bool(val)
        if isinstance(val, str):
            return val.strip().lower() in ("true", "1", "yes")
        return default

    soft = _as_bool(intent_json.get("soft_delete", True), default=True)
    permanent = _as_bool(intent_json.get("permanent", False), default=False)

    use_soft_delete = bool(soft) and not bool(permanent)
    confirmed = _as_bool(intent_json.get("confirmed", False), default=False) or _as_bool(
        intent_json.get("confirmed_by_user", False), default=False
    )
    if not use_soft_delete and not confirmed:
        return f"⚠️ Dangerous Action: Permanent deletion of '{full_path}' requires explicit user confirmation."

    try:
        if use_soft_delete:
            # 1. Try send2trash if available
            try:
                import send2trash
                send2trash.send2trash(full_path)
                return f"✅ Successfully recycled to OS trash: {full_path}"
            except (ImportError, OSError) as e:
                import logging
                logging.getLogger("DeleteFilePlugin").debug(f"send2trash unavailable, falling back to quarantine: {e}")

            # 2. Workspace .trash fallback quarantine
            trash_dir = os.path.join(WORKSPACE_DIR, ".trash")
            os.makedirs(trash_dir, exist_ok=True)
            ts = int(time.time())
            base_name = os.path.basename(full_path.rstrip("\\/"))
            dest_name = f"{ts}_{base_name}"
            dest_path = os.path.join(trash_dir, dest_name)
            shutil.move(full_path, dest_path)
            return f"✅ Successfully moved to workspace trash quarantine: .trash/{dest_name}"
        else:
            if os.path.isdir(full_path):
                shutil.rmtree(full_path)
                return f"✅ Permanently deleted directory and contents: {full_path}"
            else:
                os.remove(full_path)
                return f"✅ Permanently deleted file: {full_path}"
    except (OSError, ValueError, RuntimeError, TypeError) as e:
        return f"❌ Delete error: {str(e)}"
