import fnmatch
import os

from config import WORKSPACE_DIR, is_within_workspace

PLUGIN_METADATA = {
    "name": "List Files",
    "description": "Lists files and directories in a workspace path with type indicators, glob filtering, pagination, and dirs_first sorting",
    "version": "1.2.0",
    "tags": ["filesystem", "workspace", "directory", "listing", "glob", "pagination"],
    "author": "KokertechAI",
    "requires": [],
    "permissions": ['fs_read']
}

COMMAND_NAME = "LIST_FILES"
SCHEMA = {
    "action": "LIST_FILES",
    "path": "<optional subfolder path, default is root>",
    "pattern": "<optional glob pattern, e.g. '*.py' or '*.json'>",
    "limit": "<optional max items to return, default 100, max 500>",
    "offset": "<optional item offset, default 0>",
    "dirs_first": "<optional bool, default true: directories first>"
}

def execute(intent_json):
    sub_path = intent_json.get("path", "")
    target_dir = os.path.abspath(os.path.join(WORKSPACE_DIR, str(sub_path).lstrip("\\/")))
    pattern = intent_json.get("pattern") or intent_json.get("glob")
    raw_dirs_first = intent_json.get("dirs_first", True)
    if isinstance(raw_dirs_first, str):
        dirs_first = raw_dirs_first.strip().lower() not in ("false", "0", "no")
    else:
        dirs_first = bool(raw_dirs_first)
    
    try:
        limit = max(1, min(500, int(intent_json.get("limit", 100))))
    except (ValueError, TypeError):
        limit = 100
        
    try:
        offset = max(0, int(intent_json.get("offset", 0)))
    except (ValueError, TypeError):
        offset = 0
    
    if not is_within_workspace(target_dir, WORKSPACE_DIR):
        return "❌ Security Exception: Path traversal attempt blocked."
        
    if not os.path.exists(target_dir) or not os.path.isdir(target_dir):
        return f"❌ Directory not found: {target_dir}"
        
    try:
        raw_items = os.listdir(target_dir)
        if not raw_items: 
            return f"📂 Directory {target_dir} is empty."
        
        # Apply pattern filtering if specified
        if pattern and str(pattern).strip():
            pat = str(pattern).strip()
            raw_items = [item for item in raw_items if fnmatch.fnmatch(item, pat)]
            if not raw_items:
                return f"📂 No files in {target_dir} match pattern '{pat}'."

        if dirs_first:
            dirs = sorted([i for i in raw_items if os.path.isdir(os.path.join(target_dir, i))], key=str.lower)
            files = sorted([i for i in raw_items if not os.path.isdir(os.path.join(target_dir, i))], key=str.lower)
            items = dirs + files
        else:
            items = sorted(raw_items, key=str.lower)

        total_matching = len(items)
        sliced_items = items[offset:offset + limit]
        
        details = []
        for item in sliced_items:
            item_path = os.path.join(target_dir, item)
            item_type = "DIR" if os.path.isdir(item_path) else "FILE"
            details.append(f"[{item_type}] {item}")
            
        header = f"✅ Contents of {target_dir} ({total_matching} total, showing {len(sliced_items)}):"
        if offset > 0 or len(sliced_items) < total_matching:
            header += f" [offset {offset}, limit {limit}]"

        remaining = max(0, total_matching - (offset + len(sliced_items)))
        if remaining > 0:
            details.append(f"[... {remaining} more items truncated. Use limit=... or offset=... to view more]")
            
        return header + "\n" + "\n".join(details)
    except (OSError, ValueError, RuntimeError, TypeError) as e:
        return f"❌ Directory list error: {str(e)}"
