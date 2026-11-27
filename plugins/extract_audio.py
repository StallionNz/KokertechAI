# plugins/extract_audio.py
import os

from config import WORKSPACE_DIR, is_within_workspace
from logging_config import get_logger

logger = get_logger(name="ExtractAudio")

PLUGIN_METADATA = {
    "name": "Extract Audio",
    "description": "Transcribes audio files to text using Whisper (tiny model for low VRAM)",
    "version": "1.0.0",
    "tags": ["audio", "transcription", "whisper", "media"],
    "author": "KokertechAI",
    "requires": ["openai-whisper"],
    "permissions": ['shell']
}

COMMAND_NAME = "EXTRACT_AUDIO"
SCHEMA = {
    "action": "EXTRACT_AUDIO",
    "path": "<relative or absolute path to audio file>"
}
CHAR_LIMIT = 4000

def execute(intent_json):
    raw_path = intent_json.get("path")
    if not raw_path:
        return "❌ Missing 'path' parameter."
        
    full_path = os.path.abspath(os.path.join(WORKSPACE_DIR, str(raw_path).lstrip("\\/")))
    real_path = os.path.realpath(full_path)
    from config import is_secret_workspace_path

    # Security Gate
    if not is_within_workspace(full_path, WORKSPACE_DIR) or not is_within_workspace(real_path, WORKSPACE_DIR):
        return "❌ Security Exception: Target path is outside the strictly enforced workspace."
    if is_secret_workspace_path(full_path, WORKSPACE_DIR) or is_secret_workspace_path(real_path, WORKSPACE_DIR):
        return f"❌ Security Exception: Reading secret or sensitive path '{raw_path}' is forbidden."

    if not os.path.exists(full_path):
        return f"❌ Audio file not found: {full_path}"

    try:
        import whisper
        import warnings

        # Scope FP16 warning suppression locally instead of mutating process-wide warning filters
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore")
            # Force the 'tiny' model to protect the 2048MB Quadro VRAM limit
            model = whisper.load_model("tiny")
            result = model.transcribe(full_path, fp16=False)
        text = result["text"].strip()
        
        if not text:
            return f"⚠️ Transcription Complete, but no speech was detected in {full_path}."
            
        if len(text) > CHAR_LIMIT:
            text = text[:CHAR_LIMIT] + "\n...[TRUNCATED TO PROTECT VRAM]"
            
        return f"✅ Extracted Audio Transcript from {full_path}:\n\n{text}"
        
    except ImportError:
        return "❌ Python dependencies missing. Run: pip install openai-whisper"
    except Exception as e:  # noqa: BLE001 — audio extraction boundary returned to caller
        logger.warning(f"Audio extraction failed: {e}", exc_info=True)
        return f"❌ Audio Extraction failed: {str(e)}"