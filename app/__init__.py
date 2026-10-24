"""Load server environment before importing configuration, database or workers."""
from app.environment import load_environment

load_environment()
