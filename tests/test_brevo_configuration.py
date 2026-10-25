"""Server configuration and read-only Brevo validation; all HTTP is mocked."""
from types import SimpleNamespace

import pytest
import requests

from tests.test_brevo import brevo_env
from tests.test_brevo import enable, task, history, NOW
from tests.test_assistant import assistant_env


@pytest.mark.parametrize("key,sender,state", [("", "sender@example.com", "missing_key"),
    ("fake-key", "", "missing_sender"), ("fake-key", "not-an-email", "missing_sender")])
def test_missing_configuration_is_specific_and_no_network(brevo_env, monkeypatch, key, sender, state):
    client, _, _, brevo, _ = brevo_env
    monkeypatch.setenv("BREVO_API_KEY", key); monkeypatch.setenv("BREVO_SENDER_EMAIL", sender)
    monkeypatch.setattr(brevo.requests, "get", lambda *a, **k: pytest.fail("No network when config missing"))
    response = client.post("/api/alerts/email/verify")
    assert response.json()["state"] == state
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("http,state", [(401,"invalid_api_key"),(403,"invalid_api_key"),
    (429,"rate_limited"),(500,"provider_unavailable"),(400,"provider_error")])
def test_provider_errors_do_not_leak_secrets(brevo_env, monkeypatch, caplog, http, state):
    client, _, _, brevo, _ = brevo_env
    monkeypatch.setattr(brevo.requests, "get", lambda *a, **k: SimpleNamespace(status_code=http,
        json=lambda: {"message":"fake-not-a-real-key PRIVATE_PROVIDER_BODY"}))
    response = client.post("/api/alerts/email/verify")
    assert response.json()["state"] == state
    assert "fake-not-a-real-key" not in response.text + caplog.text
    assert "PRIVATE_PROVIDER_BODY" not in response.text + caplog.text


@pytest.mark.parametrize("relay,active,state", [(False,True,"transactional_disabled"),
    (True,False,"sender_unverified"),(True,True,"valid")])
def test_real_validation_contract_not_key_presence(brevo_env, monkeypatch, relay, active, state):
    client, _, _, brevo, sent = brevo_env
    calls = []
    def get(url, **kwargs):
        calls.append((url, kwargs))
        data = {"relay":{"enabled":relay}} if url.endswith('/account') else {
            "senders":[{"email":"sender@example.com", "active":active}]}
        return SimpleNamespace(status_code=200, json=lambda: data)
    monkeypatch.setattr(brevo.requests, "get", get)
    result = client.post("/api/alerts/email/verify").json()
    assert result["state"] == state and not sent
    assert calls[0][1]["headers"]["api-key"] == "fake-not-a-real-key"
    assert calls[0][1]["timeout"] == (5, 15) and calls[0][1]["allow_redirects"] is False
    assert client.get('/api/alerts/email/settings').json()["connected"] is False


def test_network_failure_and_unauthorized_validation(brevo_env, monkeypatch):
    client, _, _, brevo, _ = brevo_env
    def fail(*a, **k):
        raise requests.ConnectionError("fake-not-a-real-key")
    monkeypatch.setattr(brevo.requests, "get", fail)
    assert client.post('/api/alerts/email/verify').json()["state"] == "network_error"
    monkeypatch.setenv('LIFE_INBOX_REQUIRE_LOGIN','true')
    assert client.post('/api/alerts/email/verify').status_code == 401


def test_dotenv_is_anchored_and_process_environment_wins(tmp_path, monkeypatch):
    from app import environment
    root = tmp_path / 'project'; root.mkdir()
    envfile = root / '.env'
    envfile.write_text('BREVO_API_KEY=fake-file-key\nBREVO_SENDER_EMAIL=sender@example.com\nBREVO_SENDER_NAME=Life $Inbox\n')
    monkeypatch.setenv('PYTHON_DOTENV_DISABLED','0')
    monkeypatch.delenv('BREVO_API_KEY',raising=False)
    monkeypatch.delenv('BREVO_SENDER_EMAIL',raising=False)
    monkeypatch.delenv('BREVO_SENDER_NAME',raising=False)
    monkeypatch.setattr(environment, 'ENV_FILE', envfile)
    monkeypatch.chdir(tmp_path)
    assert environment.load_environment()
    import os
    assert os.environ['BREVO_API_KEY'] == 'fake-file-key'
    assert os.environ['BREVO_SENDER_NAME'] == 'Life $Inbox'
    monkeypatch.setenv('BREVO_API_KEY','fake-process-key')
    environment.load_environment()
    assert os.environ['BREVO_API_KEY'] == 'fake-process-key'
    assert 'fake-file-key' in envfile.read_text()  # Never overwrite developer file.


def test_package_startup_loads_dotenv_before_config_from_another_directory(tmp_path):
    import os
    from pathlib import Path
    import shutil
    import subprocess
    import sys
    root = tmp_path / 'project'; package = root / 'app'; package.mkdir(parents=True)
    for filename in ('__init__.py','environment.py','config.py'):
        shutil.copyfile(Path('app') / filename, package / filename)
    (root / '.env').write_text('BREVO_API_KEY=fake-startup-key\nBREVO_SENDER_EMAIL=sender@example.com\nLIFE_INBOX_ENV= LOCAL \nDATABASE_URL=sqlite:///isolated.db\n')
    outside = tmp_path / 'elsewhere'; outside.mkdir()
    env = os.environ.copy()
    for key in ('PYTHON_DOTENV_DISABLED','BREVO_API_KEY','BREVO_SENDER_EMAIL','LIFE_INBOX_ENV','DATABASE_URL'):
        env.pop(key,None)
    env['PYTHONPATH'] = str(root)
    run = subprocess.run([sys.executable,'-c',
        "import app.config,os; assert os.environ['BREVO_API_KEY']=='fake-startup-key'; assert app.config.load_config(strict=False).environment=='local'; assert app.config.load_config(strict=False).database_url=='sqlite:///isolated.db'; print('startup-config-ok')"],
        cwd=outside,env=env,capture_output=True,text=True,timeout=20)
    assert run.returncode == 0 and run.stdout.strip() == 'startup-config-ok'


def test_blank_brevo_process_values_do_not_mask_env_but_other_settings_are_preserved(tmp_path, monkeypatch):
    import os
    from app.environment import load_environment
    file = tmp_path / '.env'
    file.write_text('BREVO_API_KEY=fake-file-key\nBREVO_SENDER_EMAIL=sender@example.com\nBREVO_SENDER_NAME=File sender\nDATABASE_URL=must-not-override\n')
    monkeypatch.setenv('PYTHON_DOTENV_DISABLED','0')
    for name in ('BREVO_API_KEY','BREVO_SENDER_EMAIL','BREVO_SENDER_NAME','DATABASE_URL'):
        monkeypatch.setenv(name,'')
    load_environment(file)
    assert os.environ['BREVO_API_KEY'] == 'fake-file-key'
    assert os.environ['BREVO_SENDER_EMAIL'] == 'sender@example.com'
    assert os.environ['DATABASE_URL'] == ''
    monkeypatch.setenv('BREVO_API_KEY','real-process-value-wins')
    load_environment(file)
    assert os.environ['BREVO_API_KEY'] == 'real-process-value-wins'
    monkeypatch.setenv('PYTHON_DOTENV_DISABLED','true')
    monkeypatch.setenv('BREVO_API_KEY','')
    assert load_environment(file) is False
    assert os.environ['BREVO_API_KEY'] == ''


@pytest.mark.parametrize('failure', ['invalid_api_key','sender_unverified','network_error'])
def test_enable_requires_real_verification_and_does_not_save_on_failure(brevo_env, monkeypatch, caplog, failure):
    client, _, _, brevo, sent = brevo_env
    def get(url, **kwargs):
        if failure == 'network_error':
            raise requests.ConnectionError('fake-not-a-real-key PRIVATE_BODY')
        data = {'relay':{'enabled':True}} if url.endswith('/account') else {'senders':[]}
        return SimpleNamespace(status_code=401 if failure == 'invalid_api_key' else 200, json=lambda:data)
    monkeypatch.setattr(brevo.requests,'get',get)
    response = client.post('/api/alerts/email/settings', json={'provider':'brevo','address':'recipient@example.com',
        'timezone_name':'UTC','consent':True})
    assert response.status_code == 409
    assert client.get('/api/alerts/email/settings').json()['preferences'] is None
    assert not sent
    assert 'fake-not-a-real-key' not in response.text + caplog.text


def test_valid_enable_verifies_then_saves_without_sending_and_test_uses_server_settings(brevo_env):
    from uuid import uuid4
    client, _, _, _, sent = brevo_env
    result = enable(client)
    assert result['verification']['state'] == 'valid'
    assert result['preferences']['enabled'] == 1 and not sent
    response = client.post('/api/alerts/email/test', json={'confirm':True,'request_key':str(uuid4())})
    assert response.json()['state'] == 'sent'
    assert sent[0][1]['headers']['api-key'] == 'fake-not-a-real-key'
    assert sent[0][1]['json']['sender']['email'] == 'sender@example.com'
    assert sent[0][1]['json']['to'] == [{'email':'recipient@example.com'}]


def test_missing_configuration_keeps_pending_work_without_spending_attempts(brevo_env, monkeypatch):
    from datetime import timedelta
    client, _, db, brevo, sent = brevo_env
    enable(client); task(client,db)
    monkeypatch.delenv('BREVO_API_KEY')
    for day in range(8):
        brevo.run_cycle(NOW + timedelta(days=day))
    row = history(client)[0]
    assert row['state'] == 'pending' and row['attempts'] == 0 and not sent
    monkeypatch.setenv('BREVO_API_KEY','fake-not-a-real-key')
    brevo.run_cycle(NOW + timedelta(days=9))
    assert history(client)[0]['state'] == 'sent' and len(sent) == 1


def test_worker_loads_same_dotenv_from_other_directory_and_processes_persistent_reminder(brevo_env, tmp_path):
    import os
    import shutil
    import subprocess
    import sys
    from datetime import timedelta
    from pathlib import Path
    client, _, db, brevo, sent = brevo_env
    enable(client); task(client,db,NOW + timedelta(minutes=1)); brevo.run_cycle(NOW)
    root = tmp_path/'isolated-project'
    shutil.copytree(Path('app'),root/'app',ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    (root/'.env').write_text('BREVO_API_KEY=fake-worker-file-key\nBREVO_SENDER_EMAIL=worker@example.com\n')
    outside = tmp_path/'outside'; outside.mkdir()
    env = os.environ.copy()
    env.update(PYTHON_DOTENV_DISABLED='0',PYTHONPATH=str(root),BREVO_API_KEY='',BREVO_SENDER_EMAIL='')
    script = """
from datetime import datetime, timezone
from types import SimpleNamespace
from app.integrations import brevo
def post(url, **kwargs):
    assert kwargs['headers']['api-key'] == 'fake-worker-file-key'
    assert kwargs['json']['sender']['email'] == 'worker@example.com'
    assert kwargs['json']['to'] == [{'email':'recipient@example.com'}]
    return SimpleNamespace(status_code=201,json=lambda:{'messageId':'<dotenv-worker@test>'},headers={})
brevo.requests.post=post
brevo.run_cycle(datetime(2030,1,2,12,2,tzinfo=timezone.utc))
print('isolated-worker-ok')
"""
    run = subprocess.run([sys.executable,'-c',script],env=env,cwd=outside,capture_output=True,text=True,timeout=20)
    assert run.returncode == 0 and run.stdout.strip() == 'isolated-worker-ok'
    assert history(client)[0]['message_id'] == '<dotenv-worker@test>' and not sent


def test_configuration_status_reveals_only_presence_and_actual_embedded_worker_state(brevo_env):
    client, _, _, _, _ = brevo_env
    result = client.get('/api/alerts/email/settings').json()
    assert result['configuration']['api_key_configured'] is True
    assert result['worker']['embedded_running'] is True
    assert 'fake-not-a-real-key' not in str(result)
