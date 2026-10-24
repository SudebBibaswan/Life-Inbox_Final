"""One explicit .env location, independent of the launching terminal's directory."""
import os
from pathlib import Path

from dotenv import dotenv_values, load_dotenv

ENV_FILE = Path(__file__).resolve().parents[1] / ".env"


def load_environment(path=None):
    if os.getenv("PYTHON_DOTENV_DISABLED", "").lower() in {"1", "true", "yes", "t", "y"}:
        return False
    target = path or ENV_FILE
    loaded = load_dotenv(target, override=False, interpolate=False, encoding="utf-8-sig")
    # Nonempty deployment credentials win. Empty Brevo variables (often exported
    # by launchers) must not mask real credentials in the explicit project file.
    # Leave database, auth and all other process-variable precedence unchanged.
    values = dotenv_values(target, interpolate=False, encoding="utf-8-sig")
    for name in ("BREVO_API_KEY", "BREVO_SENDER_EMAIL", "BREVO_SENDER_NAME"):
        value = values.get(name)
        if not os.getenv(name, "").strip() and value and value.strip():
            os.environ[name] = value
            loaded = True
    return loaded
