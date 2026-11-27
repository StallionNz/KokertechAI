# plugins/capture_screen.py
import os
import logging

logger = logging.getLogger(__name__)

from config import WORKSPACE_DIR

PLUGIN_METADATA = {
    "name": "Capture & Analyze Screen",
    "description": "Captures the current screen (or specified monitor) and optionally analyzes it using a vision-capable AI model",
    "version": "1.0.0",
    "tags": ["screen", "capture", "vision", "screenshot", "analysis"],
    "author": "KokertechAI",
    "requires": ["mss", "Pillow"],
    "permissions": ['screen']
}

COMMAND_NAME = "CAPTURE_SCREEN"
SCHEMA = {
    "action": "CAPTURE_SCREEN",
    "monitor": "<optional monitor number, default 1>",
    "analyze": "<optional boolean, if true runs vision analysis>",
    "query": "<optional natural language question about the screen content>"
}


def _as_bool(val, default: bool = False) -> bool:
    if isinstance(val, bool):
        return val
    if val is None:
        return default
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        s = val.strip().lower()
        if s in ("true", "1", "yes", "y", "on"):
            return True
        if s in ("false", "0", "no", "n", "off", ""):
            return False
    return default


def execute(intent_json):
    monitor = intent_json.get("monitor", 1)
    analyze = _as_bool(intent_json.get("analyze"), default=False)
    query = str(intent_json.get("query") or "").strip()

    try:
        from copilot_features import ScreenCapture, VisionAnalyzer
    except ImportError:
        return "❌ Copilot features module not found."

    try:
        save_dir = os.path.join(WORKSPACE_DIR, "data", "screenshots")
        capture = ScreenCapture(save_dir=save_dir)
    except ImportError as e:
        return f"❌ Missing screen capture dependency: {e}\nRun: pip install mss pywin32"

    # Validate monitor parameter [ENH-11]
    monitor_idx = 1
    if isinstance(monitor, int):
        monitor_idx = max(1, monitor)
    elif isinstance(monitor, str) and monitor.strip().isdigit():
        monitor_idx = max(1, int(monitor.strip()))
    else:
        logger.debug(f"Invalid monitor parameter '{monitor}', defaulting to primary monitor (1)")
        monitor_idx = 1

    try:
        from mss.exception import ScreenShotError
    except ImportError:
        ScreenShotError = OSError

    try:
        filepath, active_window = capture.capture(monitor_index=monitor_idx)
    except (OSError, ValueError, RuntimeError, TypeError, AttributeError, ScreenShotError) as e:
        return f"❌ Screen capture failed: {e}"

    result_parts = [
        f"✅ Screen captured from {active_window}",
        f"   Saved to: {filepath}",
    ]

    if analyze or query:
        try:
            from config import CONFIG
            vision = VisionAnalyzer(provider_name=CONFIG.get("active_provider", "local_llm"), model_name=CONFIG.get("model_name", ""))
            context = f"Active window: {active_window}"
            if query:
                context = f"{context}\nUser question: {query}"
            vision_model = CONFIG.get("vision_model", "")
            model_info = f" (model: {vision_model})" if vision_model else ""
            result_parts.append(f"\n🔍 Analyzing{model_info}...")
            analysis = vision.analyze(filepath, context=context)
            result_parts.append(f"\n{analysis}")
        except (RuntimeError, OSError, ValueError, TypeError, KeyError) as e:
            result_parts.append(f"\n⚠️ Vision analysis failed: {e}")

    # Cleanup old screenshots (best-effort housekeeping — a failure here
    # must not fail the capture result; log at debug per §13 read-fallback
    # convention rather than swallowing silently).
    try:
        capture.cleanup(max_files=10)
    except (OSError, RuntimeError, ValueError) as e:
        logger.debug(f"Screenshot cleanup (max_files=10) failed (non-fatal): {e}")

    return "\n".join(result_parts)
