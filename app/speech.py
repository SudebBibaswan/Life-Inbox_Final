"""Speech to text for the copilot.

On this computer first: faster-whisper (the "small" Whisper model by default) runs here, so the voice never
leaves the machine. Its translate mode turns Hindi and Hinglish into English, which the copilot reads best.
When it is not installed, OpenAI Whisper is used if a key is set and AI is switched on. Otherwise there is no
server voice, and the page falls back to the browser's own speech recognition, or to typing.

Install the local engine with: pip install -r requirements-voice.txt
Settings: LIFE_INBOX_WHISPER_MODEL (default "small"; "base" is quicker, less accurate),
LIFE_INBOX_DISABLE_LOCAL_STT=1 to turn the local engine off.
"""

from __future__ import annotations

import io
import logging
import os
import threading
from typing import Optional

logger = logging.getLogger(__name__)

MAX_COMMAND_BYTES = 4 * 1024 * 1024  # about a minute of speech; a command is a few seconds
_model = None
_model_lock = threading.Lock()
_warming = False


def _flag(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes"}


def local_installed() -> bool:
    if _flag("LIFE_INBOX_DISABLE_LOCAL_STT"):
        return False
    try:
        import faster_whisper  # noqa: F401
    except Exception:
        return False
    return True


def _openai_ready() -> bool:
    from app.privacy import ai_enabled

    return bool(os.getenv("OPENAI_API_KEY", "").strip()) and ai_enabled()


def engine() -> Optional[str]:
    """Which engine will turn speech into text here: "local", "openai", or None (use the browser)."""
    if local_installed():
        return "local"
    if _openai_ready():
        return "openai"
    return None


def _load():
    global _model
    with _model_lock:
        if _model is None:
            from faster_whisper import WhisperModel

            size = os.getenv("LIFE_INBOX_WHISPER_MODEL", "small").strip() or "small"
            _model = WhisperModel(size, device="cpu", compute_type="int8")
    return _model


def warm_up() -> None:
    """Load the local model in the background, so the first command is not slow."""
    global _warming
    if _model is not None or _warming or not local_installed():
        return
    _warming = True

    def run():
        global _warming
        try:
            _load()
        except Exception:
            logger.warning("Could not load the local speech model.", exc_info=True)
        finally:
            _warming = False

    threading.Thread(target=run, name="whisper-warmup", daemon=True).start()


def _transcribe_local(data: bytes) -> dict:
    model = _load()
    segments, info = model.transcribe(
        io.BytesIO(data), task="translate", beam_size=1, vad_filter=True, condition_on_previous_text=False,
    )
    text = " ".join(s.text.strip() for s in segments).strip()
    return {"text": text, "engine": "local", "language": info.language}


def _transcribe_openai(data: bytes, filename: str, mime: str) -> dict:
    from app.capture.voice_extract import transcribe_audio

    result = transcribe_audio(data, original_filename=filename, mime_type=mime)
    if not result.get("available"):
        raise RuntimeError(result.get("note") or "Transcription is not available.")
    return {"text": (result.get("text") or "").strip(), "engine": "openai", "language": None}


def transcribe(data: bytes, *, filename: str, mime: str) -> dict:
    """Speech in, text out: {"text", "engine", "language"}. Raises LookupError when no engine is set up."""
    which = engine()
    if which == "local":
        return _transcribe_local(data)
    if which == "openai":
        return _transcribe_openai(data, filename, mime)
    raise LookupError("Voice is not set up on this server.")
