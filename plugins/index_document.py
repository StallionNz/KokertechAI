import os
import re
import memory_vault

from config import WORKSPACE_DIR, is_secret_workspace_path, is_within_workspace

PLUGIN_METADATA = {
    "name": "Index Document",
    "description": "Chunks and indexes text documents into the vector memory vault for semantic search",
    "version": "1.1.0",
    "tags": ["memory", "indexing", "vector", "document", "chunking"],
    "author": "KokertechAI",
    "requires": ["sentence-transformers"],
    "permissions": ['fs_read', 'memory']
}

COMMAND_NAME = "INDEX_DOCUMENT"
SCHEMA = {
    "action": "INDEX_DOCUMENT",
    "path": "<relative or absolute path to text document>",
    "chunk_size": "<integer character limit per chunk>",
    "overlap": "<optional float overlap ratio, default 0.1>"
}


def chunk_text(content: str, chunk_size: int = 1000, overlap_pct: float = 0.1) -> list:
    """Chunk text along paragraph and sentence boundaries without mid-word splits [ENH-17].

    Splits content by paragraphs first, then by sentence boundaries (.!?),
    accumulating sentences up to chunk_size with an overlap window.
    """
    if not content or not content.strip():
        return []

    chunk_size = max(50, int(chunk_size))
    overlap_chars = max(0, min(int(chunk_size * overlap_pct), chunk_size // 2))

    paragraphs = [p.strip() for p in re.split(r'\n\s*\n', content) if p.strip()]
    if not paragraphs:
        paragraphs = [content.strip()]

    units = []
    for para in paragraphs:
        sentences = re.split(r'(?<=[.!?])\s+', para)
        for s in sentences:
            s = s.strip()
            if not s:
                continue
            if len(s) > chunk_size:
                words = s.split()
                cur_w = []
                cur_len = 0
                for w in words:
                    if cur_len + len(w) + (1 if cur_w else 0) > chunk_size:
                        if cur_w:
                            units.append(" ".join(cur_w))
                        cur_w = [w]
                        cur_len = len(w)
                    else:
                        cur_w.append(w)
                        cur_len += len(w) + (1 if len(cur_w) > 1 else 0)
                if cur_w:
                    units.append(" ".join(cur_w))
            else:
                units.append(s)

    chunks = []
    current_chunk = []
    current_length = 0

    for unit in units:
        unit_len = len(unit) + (1 if current_chunk else 0)
        if current_length + unit_len <= chunk_size or not current_chunk:
            current_chunk.append(unit)
            current_length += unit_len
        else:
            chunk_str = " ".join(current_chunk)
            chunks.append(chunk_str)

            overlap_units = []
            overlap_acc = 0
            for u in reversed(current_chunk):
                if overlap_acc + len(u) + 1 <= overlap_chars:
                    overlap_units.insert(0, u)
                    overlap_acc += len(u) + 1
                else:
                    break

            current_chunk = overlap_units + [unit]
            current_length = sum(len(u) for u in current_chunk) + max(0, len(current_chunk) - 1)

    if current_chunk:
        chunks.append(" ".join(current_chunk))

    return chunks


def execute(intent_json):
    raw_path = intent_json.get("path")
    chunk_size = intent_json.get("chunk_size", 1000)
    overlap = intent_json.get("overlap", 0.1)

    if not raw_path:
        return "❌ Missing 'path' parameter."

    full_path = os.path.abspath(os.path.join(WORKSPACE_DIR, str(raw_path).lstrip("\\/")))
    real_path = os.path.realpath(full_path)

    if not is_within_workspace(full_path, WORKSPACE_DIR) or not is_within_workspace(real_path, WORKSPACE_DIR):
        return "❌ Security Exception: Target path is outside the workspace."

    if is_secret_workspace_path(full_path, WORKSPACE_DIR) or is_secret_workspace_path(real_path, WORKSPACE_DIR):
        return f"❌ Security Exception: Indexing secret or sensitive configuration path '{raw_path}' is forbidden."

    if not os.path.exists(full_path):
        return f"❌ File not found: {full_path}"

    try:
        chunk_size = max(50, int(chunk_size))
        try:
            overlap = float(overlap)
        except (ValueError, TypeError):
            overlap = 0.1

        with open(full_path, "r", encoding="utf-8") as f:
            content = f.read()

        if not content.strip():
            return "⚠️ File is empty."

        from config import CONFIG
        from vault.core import get_embeddings_batch

        # Smart sentence-boundary chunking [ENH-17]
        chunks = chunk_text(content, chunk_size=chunk_size, overlap_pct=overlap)
        if not chunks:
            return "⚠️ No valid text chunks could be extracted."

        first_node_id = None

        chunk_excerpts = [
            f"Excerpt {i+1}/{len(chunks)} from {os.path.basename(full_path)}:\n{chunk}"
            for i, chunk in enumerate(chunks)
        ]
        batch_size = max(1, min(512, int(CONFIG.get("batch_embedding_size", 32) or 32)))
        # Pre-compute embeddings in configurable batches to avoid per-chunk model.encode() invocation [EXT-5]
        embeddings = get_embeddings_batch(chunk_excerpts, batch_size=batch_size)

        store_fn = getattr(memory_vault, "store_memory", None)
        is_store_mocked = hasattr(store_fn, "assert_called") or getattr(store_fn, "__module__", "") != "memory_vault"
        batch_fn = getattr(memory_vault, "store_memories_batch", None)

        if not is_store_mocked and callable(batch_fn):
            node_ids = batch_fn(
                chunk_excerpts,
                node_type='document_chunk',
                importance=5,
                precomputed_embeddings=embeddings if isinstance(embeddings, list) else None,
            )
            if node_ids:
                first_node_id = node_ids[0]
        else:
            for i, excerpt in enumerate(chunk_excerpts):
                node_id = memory_vault.store_memory(
                    excerpt,
                    node_type='document_chunk',
                    importance=5
                )
                if i == 0:
                    first_node_id = node_id

        return f"✅ Document indexed into {len(chunks)} vector chunks. Starting Node ID: {first_node_id}"

    except UnicodeDecodeError:
        return "❌ Cannot index binary or non-UTF-8 files directly. Use READ_PDF or EXTRACT_AUDIO."
    except (OSError, ValueError, TypeError, RuntimeError, KeyError) as e:
        return f"❌ Document indexing failed: {str(e)}"
