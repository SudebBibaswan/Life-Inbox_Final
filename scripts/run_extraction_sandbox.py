"""Real UI/backend for manual Gemini checks, isolated from the personal inbox."""
import argparse
import os
from pathlib import Path
import secrets


def main():
    parser = argparse.ArgumentParser(description="Run an isolated Life Inbox UI for manual extraction testing.")
    parser.add_argument("--port", type=int, default=8001)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("Port must be between 1 and 65535.")
    root = Path(__file__).resolve().parents[1]
    directory = (root / ".engineering-extraction-sandbox").resolve()
    if not directory.is_relative_to(root):
        parser.error("Sandbox directory must remain inside the repository.")
    directory.mkdir(exist_ok=True)
    os.chdir(root)
    os.environ.update(DATABASE_URL=f"sqlite:///{(directory / 'sandbox.db').as_posix()}",
        LIFE_INBOX_UPLOAD_DIR=str(directory / "uploads"), LIFE_INBOX_ENV="local",
        LIFE_INBOX_AUTO_CREATE_TABLES="0", LIFE_INBOX_ENGINEERING_CONSOLE_ENABLED="0",
        LIFE_INBOX_ALLOW_DEV_LOGIN="0", LIFE_INBOX_REMINDER_WORKER="0", LIFE_INBOX_JOB_WORKER="1",
        LIFE_INBOX_SESSION_SECRET=secrets.token_urlsafe(32))
    from alembic import command
    from alembic.config import Config
    command.upgrade(Config("alembic.ini"), "head")
    print(f"Manual test UI: http://localhost:{args.port} (separate sandbox database)", flush=True)
    print("Connect Gemini and select your configured model in Settings. No fake extraction responses are used.", flush=True)
    import uvicorn
    uvicorn.run("app.main:app", host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
