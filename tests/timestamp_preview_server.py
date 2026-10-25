"""Disposable visual fixture. Never opens the developer inbox or live provider keys."""
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

if os.getenv('LIFE_INBOX_TIMESTAMP_PREVIEW') != '1':
    raise RuntimeError('Set LIFE_INBOX_TIMESTAMP_PREVIEW=1 for the disposable visual fixture.')
root = Path(tempfile.mkdtemp(prefix='life-inbox-timestamps-'))
os.environ.update(DATABASE_URL='sqlite:///' + (root / 'preview.db').as_posix(),
    PYTHON_DOTENV_DISABLED='1', LIFE_INBOX_AUTO_CREATE_TABLES='0', LIFE_INBOX_ENV='local',
    LIFE_INBOX_REQUIRE_LOGIN='false', LIFE_INBOX_ALLOW_DEV_LOGIN='false',
    LIFE_INBOX_EMAIL_WORKER_ENABLED='false', LIFE_INBOX_TIMEZONE='UTC',
    OPENAI_API_KEY='', GEMINI_API_KEY='', BREVO_API_KEY='')
from alembic import command
from alembic.config import Config
command.upgrade(Config('alembic.ini'), 'head')
from app.main import app
from app import database as db, timestamps
owner = db.get_or_create_default_owner_id()
db.set_current_owner_id(owner)
clock = timestamps.utc_now
timestamps.utc_now = lambda: datetime(2026, 10, 25, 9, 5, tzinfo=timezone.utc)
exchange, _ = db.begin_assistant_exchange('Prepare the presentation outline tomorrow.', 'capture', 'timestamp-visual-fixture')
timestamps.utc_now = lambda: datetime(2026, 10, 25, 9, 6, tzinfo=timezone.utc)
db.finish_assistant_exchange(exchange['id'], 'Saved. Review the presentation plan when you are ready.', 'capture_local',
    proposals=[{'title':'Prepare the presentation outline','kind':'commitment','context':'Visual test',
        'due_on':'2026-10-26','timing_text':'tomorrow'}])
db.save_personal_preferences({'display_timezone':'Asia/Kolkata'})
timestamps.utc_now = clock
db.set_current_owner_id(None)
if __name__ == '__main__':
    import uvicorn
    uvicorn.run(app, host='127.0.0.1', port=8018)
