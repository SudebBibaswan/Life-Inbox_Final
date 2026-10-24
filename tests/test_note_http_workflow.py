"""Real local HTTP server lifecycle using only temporary test data."""
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from uuid import uuid4

import requests


def test_real_server_note_workflow_survives_restart(tmp_path):
    env = os.environ.copy()
    env.update(DATABASE_URL=f"sqlite:///{tmp_path / 'http-test.db'}",
        LIFE_INBOX_UPLOAD_DIR=str(tmp_path / 'uploads'), LIFE_INBOX_AUTO_CREATE_TABLES='1',
        LIFE_INBOX_ENV='local', LIFE_INBOX_REQUIRE_LOGIN='false', LIFE_INBOX_ALLOW_DEV_LOGIN='false',
        LIFE_INBOX_EMAIL_WORKER_ENABLED='false', PYTHON_DOTENV_DISABLED='1')
    for key in ('OPENAI_API_KEY','BREVO_API_KEY','BREVO_SENDER_EMAIL'):
        env.pop(key,None)
    with socket.socket() as listener:
        listener.bind(('127.0.0.1',0)); port = listener.getsockname()[1]
    base = f'http://127.0.0.1:{port}'
    client = requests.Session(); client.trust_env = False
    def start():
        process = subprocess.Popen([sys.executable,'-m','uvicorn','app.main:app','--host','127.0.0.1','--port',str(port)],
            env=env,cwd=Path(__file__).resolve().parents[1],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        for _ in range(150):
            try:
                if client.get(base+'/api/auth/me',timeout=1).status_code == 200:
                    return process
            except requests.RequestException:
                pass
            if process.poll() is not None:
                raise AssertionError('Isolated test server stopped unexpectedly')
            time.sleep(.1)
        process.terminate(); process.wait(timeout=10)
        raise AssertionError('Isolated test server did not become ready')
    def get(path):
        response = client.get(base+path,timeout=10); response.raise_for_status(); return response.json()
    def post(path,payload):
        response = client.post(base+path,json=payload,timeout=10); response.raise_for_status(); return response.json()
    process = start()
    try:
        assert client.get(base+'/',timeout=10).status_code == 200
        assert client.get(base+'/inbox',timeout=10).status_code == 200
        assert post('/api/alerts/email/verify',{})['state'] == 'missing_key'
        saved = post('/api/assistant/messages',{'text':'UniqueKiwi original record.', 'intent':'capture','request_key':str(uuid4())})
        item = saved['source_item_id']; note = get(f'/api/assistant/notes/{item}')
        edited = client.put(base+f'/api/assistant/notes/{item}',json={
            'text':'UniqueKiwi revised record describes purple notebooks.', 'category':'ideas','expected_version':note['version']},timeout=10)
        assert edited.status_code == 200
        assert get('/api/items?q=UniqueKiwi')[0]['raw_text'] == edited.json()['raw_text']
        assert get('/api/search?q=UniqueKiwi')[0]['item_id'] == item
        answer = post('/api/assistant/messages',{'text':'UniqueKiwi purple notebooks', 'intent':'ask','request_key':str(uuid4())})
        assert any(c.get('item_id') == item for c in answer['citations'])
        assert 'purple notebooks' in answer['reply']
        process.terminate(); process.wait(timeout=10); process = start()
        assert get(f'/api/assistant/notes/{item}')['raw_text'] == edited.json()['raw_text']
        deleted = client.delete(base+f'/api/assistant/notes/{item}',json={
            'confirm':True,'expected_version':get(f'/api/assistant/notes/{item}')['version']},timeout=10)
        assert deleted.status_code == 200
        process.terminate(); process.wait(timeout=10); process = start()
        assert get('/api/items?q=UniqueKiwi') == []
        assert get('/api/search?q=UniqueKiwi') == []
        assert all(m['id'] != saved['id'] for m in get('/api/assistant/messages'))
        new = post('/api/assistant/messages',{'text':'A fresh note.', 'intent':'capture','request_key':str(uuid4())})
        assert get(f"/api/items/{new['source_item_id']}")['raw_text'] == 'A fresh note.'
    finally:
        process.terminate(); process.wait(timeout=10); client.close()
