"""cli.session — Session save/load/archive/template/backup for KokertechAI CLI."""

import gzip
import json
import logging
import os
import shutil
import zipfile
from typing import Optional
from time_utils import local_stamp_from_epoch, local_stamp_str

logger = logging.getLogger(__name__)

def _content_text(val) -> str:
    """Normalize message content to plain text across strings and multimodal lists."""
    if val is None:
        return ""
    if isinstance(val, str):
        return val
    if isinstance(val, list):
        parts = []
        for item in val:
            if isinstance(item, dict):
                parts.append(str(item.get("text", "")))
            else:
                parts.append(str(item))
        return " ".join(parts)
    return str(val)

SESSIONS_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), ".sessions")
ARCHIVE_DIR = os.path.join(SESSIONS_DIR, "archive")
BACKUP_DIR = os.path.join(SESSIONS_DIR, "backups")
TEMPLATES_DIR = os.path.join(SESSIONS_DIR, "templates")
_INDEX_FILENAME = "index.json"


def _index_path() -> str:
    return os.path.join(SESSIONS_DIR, _INDEX_FILENAME)


def _load_index() -> dict:
    idx_file = _index_path()
    if not os.path.isfile(idx_file):
        return {}
    try:
        with open(idx_file, "r", encoding="utf-8") as f:
            payload = json.load(f)
        if isinstance(payload, dict) and isinstance(payload.get("entries"), dict):
            return payload["entries"]
    except (OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
        logger.warning(f"Session index unreadable; starting empty: {exc}")
    return {}


def _save_index(entries: dict) -> None:
    idx_file = _index_path()
    os.makedirs(SESSIONS_DIR, exist_ok=True)
    tmp = idx_file + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "entries": entries}, f, ensure_ascii=False)
        os.replace(tmp, idx_file)
    except OSError as exc:
        logger.warning(f"Session index save failed: {exc}")
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def _build_index_entry(data: dict, path: str, st: os.stat_result) -> dict:
    summary = _session_summary(data, path)
    summary_no_path = {k: v for k, v in summary.items() if k != "path"}
    return {
        "mtime_ns": st.st_mtime_ns,
        "size": st.st_size,
        "summary": summary_no_path,
    }


def _upsert_index_entry(fname: str, data: dict, path: str) -> None:
    try:
        st = os.stat(path)
    except OSError:
        return
    entries = _load_index()
    entries[fname] = _build_index_entry(data, path, st)
    _save_index(entries)


def _remove_index_entry(fname: str) -> None:
    entries = _load_index()
    if fname in entries:
        entries.pop(fname, None)
        _save_index(entries)


def _ensure_dirs() -> None:
    for d in (SESSIONS_DIR, ARCHIVE_DIR, BACKUP_DIR, TEMPLATES_DIR):
        os.makedirs(d, exist_ok=True)


def _safe_name(name: str) -> str:
    safe = "".join(c for c in name if c.isalnum() or c in "_- ").strip()
    if not safe:
        return "session"
    if safe.lower() == "index":
        return "session_index"
    return safe


def _path_for(name: str, subdir: str = "") -> str:
    _ensure_dirs()
    safe = _safe_name(name)
    base = os.path.join(SESSIONS_DIR, subdir) if subdir else SESSIONS_DIR
    return os.path.join(base, f"{safe}.json")


def _read_session_file(path: str) -> Optional[dict]:
    if not os.path.isfile(path):
        # Try .json.gz
        gz_path = path + ".gz"
        if os.path.isfile(gz_path):
            try:
                with gzip.open(gz_path, "rt", encoding="utf-8") as f:
                    data = json.load(f)
                return data if isinstance(data, dict) else None
            except (OSError, json.JSONDecodeError, gzip.BadGzipFile):
                return None
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _session_summary(data: dict, path: str) -> dict:
    return {
        "name": data.get("name", os.path.basename(path).removesuffix(".json").removesuffix(".gz")),
        "message_count": data.get("message_count", 0),
        "tags": data.get("tags", []),
        "favorite": data.get("favorite", False),
        "duration_minutes": data.get("duration_minutes", 0),
        "word_count": data.get("word_count", 0),
        "parent_session": data.get("parent_session", ""),
        "created": data.get("created", "?"),
        "updated": data.get("updated", "?"),
        "path": path,
    }


def _get_mtime_or_now(path: str) -> str:
    if os.path.isfile(path):
        try:
            return local_stamp_from_epoch(os.path.getmtime(path)).strftime("%Y-%m-%d %H:%M:%S")
        except OSError:
            pass
    return local_stamp_str("%Y-%m-%d %H:%M:%S")


# ── Core CRUD ──

def save_session(name: str, chat_history: list, context_summary: str = "",
                 tags: Optional[list] = None, notes: str = "",
                 parent_session: str = "", duration_minutes: float = 0,
                 config_overrides: Optional[dict] = None) -> str:
    _ensure_dirs()
    safe = _safe_name(name)
    path = os.path.join(SESSIONS_DIR, f"{safe}.json")

    existing = None
    existing_tags = []
    existing_notes = ""
    if os.path.isfile(path):
        existing = _read_session_file(path)
        if existing:
            existing_tags = existing.get("tags") or []
            existing_notes = existing.get("notes") or ""

    merged_tags = list(set((tags or []) + existing_tags))
    merged_notes = f"{existing_notes}\n{notes}".strip() if notes else existing_notes

    data = {
        "name": safe, "chat_history": chat_history,
        "context_summary": context_summary,
        "message_count": len(chat_history),
        "tags": merged_tags, "notes": merged_notes,
        "favorite": (existing or {}).get("favorite", False) if existing else False,
        "parent_session": parent_session,
        "duration_minutes": round(duration_minutes, 1),
        "word_count": sum(len(_content_text(m.get("content", "")).split()) for m in chat_history if isinstance(m, dict)),
        "config_overrides": config_overrides or {},
        "created": _get_mtime_or_now(path),
        "updated": local_stamp_str("%Y-%m-%d %H:%M:%S"),
    }

    # Backup before save
    if os.path.isfile(path):
        _backup_file(path)

    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)
    _upsert_index_entry(os.path.basename(path), data, path)
    return path


def load_session(name: str) -> Optional[dict]:
    _ensure_dirs()
    path = _path_for(name)
    data = _read_session_file(path)
    if data is None:
        path = _path_for(name, "archive")
        data = _read_session_file(path)
    return data


def merge_session(base_name: str, merge_name: str) -> Optional[dict]:
    base = load_session(base_name)
    merge = load_session(merge_name)
    if base is None or merge is None:
        return None
    # Merge with dedup: skip messages from merge that already appear in base
    base_content = {_content_text(m.get("content", "")) for m in base.get("chat_history", []) if isinstance(m, dict)}
    for m in merge.get("chat_history", []):
        if isinstance(m, dict) and _content_text(m.get("content", "")) not in base_content:
            base["chat_history"].append(m)
            base_content.add(_content_text(m.get("content", "")))
    base["message_count"] = len(base["chat_history"])
    base["updated"] = local_stamp_str("%Y-%m-%d %H:%M:%S")
    base_tags = base.get("tags") or []
    merge_tags = merge.get("tags") or []
    base["tags"] = list(set(base_tags + merge_tags))
    return base


def delete_session(name: str) -> bool:
    path = _path_for(name)
    is_main = True
    if not os.path.isfile(path):
        is_main = False
        path = _path_for(name, "archive")
        if not os.path.isfile(path):
            return False
    try:
        os.remove(path)
        if is_main:
            _remove_index_entry(os.path.basename(path))
        return True
    except OSError:
        return False


def rename_session(old: str, new: str) -> bool:
    old_path = _path_for(old)
    if not os.path.isfile(old_path):
        return False
    new_path = _path_for(new)
    if os.path.isfile(new_path):
        return False
    try:
        os.rename(old_path, new_path)
        _remove_index_entry(os.path.basename(old_path))
        # Update name inside file
        data = _read_session_file(new_path)
        if data:
            data["name"] = _safe_name(new)
            data["updated"] = local_stamp_str("%Y-%m-%d %H:%M:%S")
            with open(new_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            _upsert_index_entry(os.path.basename(new_path), data, new_path)
        return True
    except OSError:
        return False


def copy_session(source: str, dest: str) -> bool:
    src = load_session(source)
    if src is None:
        return False
    save_session(
        name=dest, chat_history=src.get("chat_history", []),
        context_summary=src.get("context_summary", ""),
        tags=src.get("tags"), notes=src.get("notes", ""),
        parent_session=src.get("parent_session", ""),
        duration_minutes=src.get("duration_minutes", 0),
    )
    return True


# ── Listing & search ──

def list_sessions(tag_filter: str = "", favorites_only: bool = False) -> list:
    _ensure_dirs()
    sessions = []
    index_entries = _load_index()
    dirty = False
    seen = set()
    try:
        with os.scandir(SESSIONS_DIR) as it:
            for entry in it:
                fname = entry.name
                if not fname.endswith(".json") or fname == _INDEX_FILENAME:
                    continue
                try:
                    if not entry.is_file():
                        continue
                    st = entry.stat()
                except OSError:
                    continue
                seen.add(fname)
                path = entry.path
                cached = index_entries.get(fname)
                if (
                    isinstance(cached, dict)
                    and cached.get("mtime_ns") == st.st_mtime_ns
                    and cached.get("size") == st.st_size
                    and isinstance(cached.get("summary"), dict)
                ):
                    summary = dict(cached["summary"])
                    summary["path"] = path
                else:
                    data = _read_session_file(path)
                    if data is None:
                        continue
                    index_entry = _build_index_entry(data, path, st)
                    index_entries[fname] = index_entry
                    summary = dict(index_entry["summary"])
                    summary["path"] = path
                    dirty = True

                if tag_filter and tag_filter not in summary.get("tags", []):
                    continue
                if favorites_only and not summary.get("favorite", False):
                    continue
                sessions.append(summary)
    except OSError:
        pass

    stale_keys = [k for k in index_entries if k not in seen]
    if stale_keys:
        for k in stale_keys:
            index_entries.pop(k, None)
        dirty = True
    if dirty:
        _save_index(index_entries)

    # Sort: favorites first, then newest updated first
    sessions.sort(key=lambda s: (s.get("favorite", False), s.get("updated", "")),
                  reverse=True)
    return sessions


def search_sessions(term: str) -> list:
    _ensure_dirs()
    results = []
    term_lower = term.lower()
    for fname in os.listdir(SESSIONS_DIR):
        if not fname.endswith(".json") or fname == _INDEX_FILENAME:
            continue
        path = os.path.join(SESSIONS_DIR, fname)
        data = _read_session_file(path)
        if data is None:
            continue
        if term_lower in data.get("name", "").lower():
            results.append(_session_summary(data, path))
            continue
        # Full-text search all message content
        for msg in data.get("chat_history", []):
            if isinstance(msg, dict) and term_lower in _content_text(msg.get("content", "")).lower():
                results.append(_session_summary(data, path))
                break
    results.sort(key=lambda s: s.get("updated", ""), reverse=True)
    return results


def get_last_session() -> Optional[dict]:
    sessions = list_sessions()
    if not sessions:
        return None
    # Sort strictly by updated timestamp descending so the most recently active session is returned
    most_recent = max(sessions, key=lambda s: s.get("updated", ""))
    return load_session(most_recent["name"])


def get_last_n_sessions(n: int = 3) -> list:
    sessions = list_sessions()[:n]
    return sessions


# ── Favorites ──

def toggle_favorite(name: str) -> bool:
    path = _path_for(name)
    data = _read_session_file(path)
    if data is None:
        return False
    data["favorite"] = not data.get("favorite", False)
    data["updated"] = local_stamp_str("%Y-%m-%d %H:%M:%S")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    _upsert_index_entry(os.path.basename(path), data, path)
    return True


# ── Archive ──

def archive_session(name: str) -> bool:
    src = _path_for(name)
    if not os.path.isfile(src):
        return False
    dest = os.path.join(ARCHIVE_DIR, os.path.basename(src))
    try:
        shutil.move(src, dest)
        _remove_index_entry(os.path.basename(src))
        return True
    except OSError:
        return False


def unarchive_session(name: str) -> bool:
    src = os.path.join(ARCHIVE_DIR, f"{_safe_name(name)}.json")
    if not os.path.isfile(src):
        return False
    dest = _path_for(name)
    try:
        shutil.move(src, dest)
        data = _read_session_file(dest)
        if data is not None:
            _upsert_index_entry(os.path.basename(dest), data, dest)
        return True
    except OSError:
        return False


def list_archived() -> list:
    os.makedirs(ARCHIVE_DIR, exist_ok=True)
    try:
        return [f.removesuffix(".json") for f in os.listdir(ARCHIVE_DIR)
                if f.endswith(".json")]
    except OSError:
        return []


# ── Backup ──

def _backup_file(path: str) -> None:
    os.makedirs(BACKUP_DIR, exist_ok=True)
    try:
        ts = local_stamp_str("%Y%m%d_%H%M%S")
        name = os.path.basename(path)
        backup_path = os.path.join(BACKUP_DIR, f"{ts}_{name}")
        shutil.copy2(path, backup_path)
        # Keep only last 5 backups per file
        all_backups = sorted(
            [f for f in os.listdir(BACKUP_DIR) if f.endswith(f"_{name}")],
            reverse=True)
        for old in all_backups[5:]:
            try:
                os.remove(os.path.join(BACKUP_DIR, old))
            except OSError:
                pass
    except OSError as exc:
        logger.warning(f"Session backup failed for {path}: {exc}")


# ── Integrity check ──

def integrity_check() -> dict:
    _ensure_dirs()
    result = {"total": 0, "ok": 0, "corrupt": [], "empty": []}
    try:
        for fname in os.listdir(SESSIONS_DIR):
            if not fname.endswith(".json") or fname == _INDEX_FILENAME:
                continue
            result["total"] += 1
            path = os.path.join(SESSIONS_DIR, fname)
            data = _read_session_file(path)
            if data is None:
                result["corrupt"].append(fname)
            elif not data.get("chat_history"):
                result["empty"].append(fname)
            else:
                result["ok"] += 1
    except OSError:
        pass
    return result


# ── Templates ──

def session_to_template(name: str, template_name: str) -> bool:
    data = load_session(name)
    if data is None:
        return False
    template = {
        "name": template_name,
        "system_prompt": "",
        "first_message": "",
        "description": data.get("notes", ""),
        "created": local_stamp_str("%Y-%m-%d %H:%M:%S"),
    }
    history = data.get("chat_history", [])
    for m in history:
        if m.get("role") == "system" and not template["system_prompt"]:
            template["system_prompt"] = m.get("content", "")
        if m.get("role") == "user" and not template["first_message"]:
            template["first_message"] = m.get("content", "")
        if template["system_prompt"] and template["first_message"]:
            break
    os.makedirs(TEMPLATES_DIR, exist_ok=True)
    path = os.path.join(TEMPLATES_DIR, f"{_safe_name(template_name)}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(template, f, indent=2, ensure_ascii=False)
    return True


def session_from_template(template_name: str, session_name: str = "") -> Optional[dict]:
    path = os.path.join(TEMPLATES_DIR, f"{_safe_name(template_name)}.json")
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            template = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(template, dict):
        return None
    history = []
    if template.get("system_prompt"):
        history.append({"role": "system", "content": template["system_prompt"]})
    if template.get("first_message"):
        history.append({"role": "user", "content": template["first_message"]})
    return {
        "name": session_name or template_name,
        "chat_history": history,
        "context_summary": "",
        "message_count": len(history),
        "tags": ["template"],
        "template_name": template_name,
    }


def list_templates() -> list:
    os.makedirs(TEMPLATES_DIR, exist_ok=True)
    try:
        return [f.removesuffix(".json") for f in os.listdir(TEMPLATES_DIR)
                if f.endswith(".json")]
    except OSError:
        return []


# ── Bulk export ──

def export_sessions_bulk(tag: Optional[str] = None) -> Optional[str]:
    sessions = list_sessions(tag_filter=tag or "")
    if not sessions:
        return None
    ts = local_stamp_str("%Y%m%d_%H%M%S")
    zip_name = f"sessions_export_{ts}.zip"
    zip_path = os.path.join(SESSIONS_DIR, zip_name)
    try:
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for s in sessions:
                data = load_session(s["name"])
                if data:
                    zf.writestr(f"{s['name']}.json",
                                json.dumps(data, indent=2, ensure_ascii=False))
        return zip_path
    except OSError:
        return None


def import_session(filepath: str, as_name: str = "") -> Optional[str]:
    if not os.path.isfile(filepath):
        return None
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    name = as_name or data.get("name", os.path.basename(filepath).removesuffix(".json"))
    return save_session(
        name=name, chat_history=data.get("chat_history", []),
        context_summary=data.get("context_summary", ""),
        tags=data.get("tags"), notes=data.get("notes", ""),
        parent_session=data.get("parent_session", ""),
    )


# ── Stats ──

def get_session_duration(name: str) -> float:
    data = load_session(name)
    if data is None:
        return 0
    return data.get("duration_minutes", 0)


def get_session_word_count(name: str) -> int:
    data = load_session(name)
    if data is None:
        return 0
    return sum(len(_content_text(m.get("content", "")).split()) for m in data.get("chat_history", []) if isinstance(m, dict))


# ── Session notes ──

def set_session_notes(name: str, notes: str) -> bool:
    path = _path_for(name)
    data = _read_session_file(path)
    if data is None:
        return False
    data["notes"] = notes
    data["updated"] = local_stamp_str("%Y-%m-%d %H:%M:%S")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    _upsert_index_entry(os.path.basename(path), data, path)
    return True


def get_session_notes(name: str) -> str:
    data = load_session(name)
    if data is None:
        return ""
    return data.get("notes", "")
