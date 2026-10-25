"""Never import developer secrets from .env into isolated automated tests."""
import os

os.environ["PYTHON_DOTENV_DISABLED"] = "1"
for name in ("GEMINI_API_KEY", "GEMINI_MODEL", "GEMINI_TRANSCRIPTION_MODEL", "LIFE_INBOX_AI_PROVIDER"):
    os.environ.pop(name, None)
