"""Start the loopback-only app with console access for one explicitly chosen account.

Run: python -m scripts.run_engineering
Saves a local operator ID grant, never credentials. Production ignores this file.
"""
from __future__ import annotations

import argparse
import os
import json
from pathlib import Path


def operator_id(email: str) -> int:
    from app.database import get_user_by_email

    user = get_user_by_email(email.strip().lower())
    if user is None:
        raise ValueError("Account not found. Create a password account in Life Inbox first, then run this command again.")
    if user.get("auth_provider") not in {"password", "google"}:
        raise ValueError("Choose a password or Google account. Passwordless Dev Login and Local Owner cannot access system telemetry.")
    return int(user["id"])


def main():
    parser = argparse.ArgumentParser(description="Start Life Inbox locally with the Engineering Console enabled.")
    parser.add_argument("--email", help="Existing password/Google account to explicitly authorize; prompted if omitted")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--configure-only", action="store_true", help="Save local console access without starting another server")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("Port must be between 1 and 65535.")
    if os.getenv("LIFE_INBOX_ENV", "local") != "local":
        parser.error("This helper is for local mode only. Configure production operator grants explicitly.")

    # Same working directory as the documented startup, so relative DB paths agree.
    os.chdir(Path(__file__).resolve().parents[1])
    email = args.email or input("Password/Google account email to authorize: ")
    if not email.strip():
        parser.error("An account email is required.")

    from alembic import command
    from alembic.config import Config
    command.upgrade(Config("alembic.ini"), "head")
    try:
        selected_id = operator_id(email)
    except ValueError as exc:
        parser.error(str(exc))

    os.environ["LIFE_INBOX_ENGINEERING_CONSOLE_ENABLED"] = "1"
    os.environ["LIFE_INBOX_ENGINEERING_USER_IDS"] = str(selected_id)
    settings_path = Path("data/engineering-local.json")
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(json.dumps({"enabled": True, "user_ids": [selected_id]}), encoding="utf-8")
    print("Saved local console configuration. Normal Uvicorn restarts will retain it.")
    print(f"Engineering Console enabled for the selected account (ID {selected_id}).")
    print(f"Sign in with that account, then open http://127.0.0.1:{args.port}/engineering")
    if args.configure_only:
        print("Restart your existing server once if it was started before this update.")
        return
    print("Stop any existing server on this port before starting this helper.")
    import uvicorn
    uvicorn.run("app.main:app", host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
