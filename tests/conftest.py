"""Never import developer secrets from .env into isolated automated tests."""
import os

os.environ["PYTHON_DOTENV_DISABLED"] = "1"
