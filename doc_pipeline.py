"""
doc_pipeline.py — Document pipeline orchestrator for batch processing.

Sprint 4 Stream F: orchestrates extract → OCR → index → store pipeline
for mixed file types (PDF, image, text) with progress tracking.

Pipeline stages:
  1. Classify file by extension (pdf / image / text / skip)
  2. Extract text content (plain text, PyPDF2 for PDFs, pytesseract OCR for images)
  3. (Optional) Index into memory_vault store
  4. Return structured PipelineResult for each file

Thread-safe: process_batch_async wraps the batch in a daemon thread.
"""

import os
import threading
from dataclasses import dataclass, field
from typing import Optional, List, Callable


from logging_config import get_logger


logger = get_logger(name="DocPipeline")

WORKSPACE_DIR = os.path.dirname(os.path.abspath(__file__))


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------


@dataclass
class PipelineResult:
    """Result of processing a single file through the pipeline."""

    filepath: str
    status: str          # "success" | "skipped" | "error"
    file_type: str       # "pdf" | "image" | "text" | "skip"
    extracted_text: str = ""
    node_ids: List[int] = field(default_factory=list)
    error: str = ""


@dataclass
class PipelineProgress:
    """Aggregate progress across a batch of files."""

    total: int = 0
    completed: int = 0
    results: List[PipelineResult] = field(default_factory=list)
    current_file: str = ""
    current_step: str = ""
    chunk_index: int = 0
    chunk_total: int = 0

    @property
    def percent(self) -> int:
        """Percentage of files completed (0–100) with granular chunk fraction [ENH-35]."""
        if self.total == 0:
            return 0
        base = self.completed / self.total
        if self.chunk_total > 0 and self.chunk_index > 0:
            chunk_fraction = (self.chunk_index / self.chunk_total) / self.total
            base += chunk_fraction
        return min(100, int(base * 100))


# ---------------------------------------------------------------------------
# Step 1: File classification
# ---------------------------------------------------------------------------

_TEXT_EXTENSIONS = frozenset({
    ".txt", ".md", ".rst", ".py", ".js", ".ts", ".html", ".css", ".json",
    ".xml", ".yaml", ".yml", ".toml", ".ini", ".log",
    ".csv", ".tsv", ".sql", ".sh", ".bat", ".ps1", ".gitignore",
    ".dockerfile",
})

_IMAGE_EXTENSIONS = frozenset({
    ".png", ".jpg", ".jpeg", ".bmp", ".tiff", ".tif", ".gif", ".webp",
})

_PDF_EXTENSIONS = frozenset({".pdf",})

_SKIP_EXTENSIONS = frozenset({
    ".exe", ".dll", ".so", ".dylib", ".bin", ".dat", ".db", ".sqlite",
    ".pyc", ".pyo", ".pyd", ".zip", ".tar", ".gz", ".bz2", ".xz",
    ".7z", ".rar", ".iso", ".img", ".deb", ".rpm", ".msi",
    ".o", ".a", ".lib", ".obj", ".class", ".jar", ".war",
    ".mp3", ".mp4", ".avi", ".mov", ".wav", ".flac", ".ogg",
    ".woff", ".woff2", ".ttf", ".otf", ".eot",
    ".env", ".cfg", ".conf", ".key", ".pem", ".pfx", ".p12",
})

_MAX_TEXT_FILE_BYTES = 10 * 1024 * 1024
_MAX_PDF_PAGES = 500


def _classify_file(filepath: str) -> str:
    """Classify a file by its extension.

    Returns one of the following strings:
        - ``"pdf"``  — PDF document (processed with PyPDF2)
        - ``"image"`` — Image file (processed with OCR via pytesseract)
        - ``"text"``  — Plain-text file (read directly)
        - ``"skip"``  — Binary or unsupported format (skipped)
    """
    base_lower = os.path.basename(filepath).lower()
    from config import is_secret_workspace_path
    if (
        base_lower in (".env", "app_settings.json", "user_identity.json")
        or base_lower.startswith(".env.")
        or is_secret_workspace_path(filepath, WORKSPACE_DIR)
    ):
        return "skip"
    _, ext = os.path.splitext(filepath)
    ext = ext.lower()
    if ext in _SKIP_EXTENSIONS:
        return "skip"
    if ext in _TEXT_EXTENSIONS:
        return "text"
    if ext in _PDF_EXTENSIONS:
        return "pdf"
    if ext in _IMAGE_EXTENSIONS:
        return "image"
    return "skip"


# ---------------------------------------------------------------------------
# Step 2: Text extraction
# ---------------------------------------------------------------------------


def _extract_text(filepath: str, file_type: str) -> str:
    """Extract text from a file based on its type.

    Args:
        filepath: Absolute path to the file.
        file_type: One of ``"text"``, ``"pdf"``, ``"image"`` (from ``_classify_file``).

    Returns:
        Extracted text content, or empty string on failure.
    """
    if not os.path.isfile(filepath):
        return ""

    if file_type == "text":
        return _extract_plain_text(filepath)
    elif file_type == "pdf":
        return _extract_pdf_text(filepath)
    elif file_type == "image":
        return _extract_image_text(filepath)
    else:
        return ""


def _extract_plain_text(filepath: str) -> str:
    """Read a plain-text file as UTF-8, with fallback encodings and size bound."""
    try:
        if os.path.getsize(filepath) > _MAX_TEXT_FILE_BYTES:
            logger.warning("Skipping oversized text file (%s > %d bytes)", filepath, _MAX_TEXT_FILE_BYTES)
            return ""
    except OSError:
        return ""
    for encoding in ("utf-8", "latin-1", "cp1252"):
        try:
            with open(filepath, "r", encoding=encoding) as f:
                return f.read(_MAX_TEXT_FILE_BYTES)
        except (UnicodeDecodeError, OSError):
            continue
    return ""


def _extract_pdf_text(filepath: str) -> str:
    """Extract text from a PDF using PyPDF2 with a page-count cap."""
    try:
        import PyPDF2
        text_parts = []
        with open(filepath, "rb") as f:
            reader = PyPDF2.PdfReader(f)
            for idx, page in enumerate(reader.pages):
                if idx >= _MAX_PDF_PAGES:
                    break
                page_text = page.extract_text()
                if page_text:
                    text_parts.append(page_text)
        return "\n".join(text_parts)
    except ImportError:
        logger.debug("PyPDF2 not available — skipping PDF extraction")
        return ""
    except Exception as exc:  # noqa: BLE001 — PDF extraction fallback returns empty text
        logger.debug(f"PDF extraction failed for {filepath}: {exc}")
        return ""


def _extract_image_text(filepath: str) -> str:
    """Extract text from an image using OCR (pytesseract)."""
    try:
        from PIL import Image
        import pytesseract
        with Image.open(filepath) as img:
            text = pytesseract.image_to_string(img)
            return text.strip()
    except ImportError:
        logger.debug("pytesseract/Pillow not available — skipping OCR")
        return ""
    except Exception as exc:  # noqa: BLE001 — OCR extraction fallback returns empty text
        logger.debug(f"OCR failed for {filepath}: {exc}")
        return ""


# ---------------------------------------------------------------------------
# Step 3: Single file processing
# ---------------------------------------------------------------------------


def process_file(filepath: str, chunk_size: int = 2000) -> PipelineResult:
    """Process a single file through the pipeline.

    Args:
        filepath: Absolute path to the file.
        chunk_size: Maximum characters per chunk (unused in current
            implementation; reserved for future splitting).

    Returns:
        A ``PipelineResult`` with extracted text and metadata.
    """
    file_type = _classify_file(filepath)

    if file_type == "skip":
        return PipelineResult(
            filepath=filepath,
            status="skipped",
            file_type="skip",
        )

    text = _extract_text(filepath, file_type)
    if not text or not text.strip():
        return PipelineResult(
            filepath=filepath,
            status="error",
            file_type=file_type,
            error="No extractable text",
        )

    return PipelineResult(
        filepath=filepath,
        status="success",
        file_type=file_type,
        extracted_text=text.strip(),
    )


# ---------------------------------------------------------------------------
# Step 4: Batch processing
# ---------------------------------------------------------------------------


def _dispatch_progress(progress_callback: Optional[Callable], progress: PipelineProgress) -> None:
    """Safely dispatch progress to callback with fallback to 2-arg signature [ENH-35]."""
    if not progress_callback:
        return
    try:
        progress_callback(progress)
    except TypeError:
        try:
            progress_callback(progress.completed, progress.total)
        except (TypeError, ValueError, RuntimeError, AttributeError, OSError) as cb_exc:
            logger.debug(f"Progress callback failed: {cb_exc}")
    except (ValueError, RuntimeError, AttributeError, OSError) as cb_exc:
        logger.debug(f"Progress callback failed: {cb_exc}")


def process_batch(
    filepaths: List[str],
    progress_callback: Optional[Callable] = None,
    chunk_size: int = 2000,
    index_to_vault: bool = False,
    stop_event: Optional[threading.Event] = None,
) -> PipelineProgress:
    """Process multiple files sequentially, with optional progress reporting.

    Args:
        filepaths: List of absolute file paths to process.
        progress_callback: Optional callable called with ``(completed, total)``
            after each file.
        chunk_size: Maximum characters per chunk (passed to ``process_file``).
        index_to_vault: If ``True``, store extracted text into ``memory_vault``
            via ``memory_vault.store_memory``.
        stop_event: Optional threading.Event to signal early cancellation.

    Returns:
        A ``PipelineProgress`` aggregating results.
    """
    progress = PipelineProgress(total=len(filepaths))

    for fp in filepaths:
        if stop_event is not None and stop_event.is_set():
            logger.info("Batch processing cancelled by stop_event")
            break
        progress.current_file = os.path.basename(fp)
        progress.current_step = "Extracting"
        result = process_file(fp, chunk_size=chunk_size)

        if result.status == "success" and index_to_vault:
            if stop_event is not None and stop_event.is_set():
                logger.info("Vault indexing cancelled by stop_event")
                break
            try:
                import memory_vault
                # Smart chunking & granular progress [ENH-17 / ENH-35]
                try:
                    from plugins.index_document import chunk_text
                    chunks = chunk_text(result.extracted_text, chunk_size=chunk_size)
                except (ImportError, AttributeError):
                    chunks = [
                        result.extracted_text[i : i + chunk_size]
                        for i in range(0, len(result.extracted_text), chunk_size)
                    ] if chunk_size > 0 else [result.extracted_text]

                if not chunks:
                    chunks = [result.extracted_text]

                total_chunks = len(chunks)
                pending_contents: List[str] = []
                for c_idx, chunk in enumerate(chunks):
                    if stop_event is not None and stop_event.is_set():
                        break
                    progress.chunk_index = c_idx + 1
                    progress.chunk_total = total_chunks
                    progress.current_step = f"Indexing chunk {c_idx + 1}/{total_chunks}"
                    _dispatch_progress(progress_callback, progress)

                    pending_contents.append(
                        f"[{os.path.basename(fp)}] (part {c_idx + 1}/{total_chunks})\n{chunk}"
                        if total_chunks > 1
                        else f"[{os.path.basename(fp)}] {chunk}"
                    )

                if pending_contents:
                    # One embedding batch + one commit for the whole document
                    # instead of a transaction and cache invalidation per chunk.
                    result.node_ids.extend(
                        memory_vault.store_memories_batch(
                            pending_contents,
                            node_type="document",
                            importance=5,
                        )
                    )
            except (OSError, ValueError, TypeError, RuntimeError, KeyError) as exc:
                result.status = "error"
                result.error = f"Vault indexing failed: {exc}"

        progress.completed += 1
        progress.chunk_index = 0
        progress.chunk_total = 0
        progress.current_step = "Done"
        progress.results.append(result)

        _dispatch_progress(progress_callback, progress)

    return progress


# ---------------------------------------------------------------------------
# Step 5: Async batch processing
# ---------------------------------------------------------------------------


def process_batch_async(
    filepaths: List[str],
    progress_callback: Optional[Callable] = None,
    done_callback: Optional[Callable] = None,
    index_to_vault: bool = False,
    chunk_size: int = 2000,
    stop_event: Optional[threading.Event] = None,
) -> threading.Thread:
    """Process files in a background thread.

    Args:
        filepaths: List of absolute file paths to process.
        progress_callback: Called with ``(completed, total)`` after each file.
        done_callback: Called with the ``PipelineProgress`` result when all
            files have been processed.
        index_to_vault: If ``True``, store extracted text into memory_vault.
        chunk_size: Passed to ``process_file``.
        stop_event: Optional threading.Event to signal early cancellation.

    Returns:
        A daemon ``threading.Thread`` that has already been started.
    """
    def _run():
        try:
            result = process_batch(
                filepaths,
                progress_callback=progress_callback,
                index_to_vault=index_to_vault,
                chunk_size=chunk_size,
                stop_event=stop_event,
            )
            if done_callback:
                try:
                    done_callback(result)
                except Exception:  # noqa: BLE001, S110 — batch done callback must not abort the run
                    logger.debug("Batch done callback raised", exc_info=True)
        except Exception as exc:  # noqa: BLE001 — async batch boundary (logged)
            logger.error(f"Async batch processing failed: {exc}")

    thread = threading.Thread(target=_run, daemon=True, name="doc-pipeline")
    thread.start()
    return thread
