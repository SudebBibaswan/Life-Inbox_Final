"""Canonical note CRUD synchronizes active views, not historical message copies."""
from fastapi.testclient import TestClient
from sqlalchemy import select
import pytest

from tests.test_assistant import assistant_env, capture


@pytest.mark.parametrize('kind', ['url', 'pdf', 'image', 'voice'])
def test_remove_individual_memory_capture(assistant_env, monkeypatch, tmp_path, kind):
    client, app, db = assistant_env
    from app.capture.storage import store_pdf_bytes, store_image_bytes, store_audio_bytes
    monkeypatch.setenv('LIFE_INBOX_UPLOAD_DIR', str(tmp_path / 'uploads'))
    storage = {'pdf': lambda: store_pdf_bytes(b'test fixture'),
               'image': lambda: store_image_bytes(b'test fixture', '.png'),
               'voice': lambda: store_audio_bytes(b'test fixture', '.wav')}
    relative = storage[kind]() if kind in storage else None
    owner = client.get('/api/auth/me').json()['id']
    other = capture(client, 'Keep this unrelated saved memory.')['source_item_id']
    with db.SessionLocal() as session:
        item = db.InboxItemRecord(owner_user_id=owner, item_type=kind, raw_text='',
            extracted_text='UniqueCoconut saved document.', storage_path=relative,
            source_url='https://example.com' if kind == 'url' else None, processing_status='ready',
            created_at='2026-10-25T00:00:00+00:00')
        session.add(item)
        session.add(db.AssistantEmbeddingRecord(owner_user_id=owner, fingerprint='stale', model='fake', vector_json='[1]'))
        session.commit()
        item_id = item.id
    before = note(client, item_id)
    endpoint = f'/api/assistant/notes/{item_id}'
    assert client.put(endpoint, json={'text':'Cannot overwrite a file', 'expected_version':before['version']}).status_code == 404
    assert client.request('DELETE', endpoint, json={'confirm':False, 'expected_version':before['version']}).status_code == 400
    with TestClient(app) as stranger:
        stranger.post('/api/auth/dev-login', json={'email':'foreign@example.com'})
        assert stranger.get(endpoint).status_code == 404
        assert stranger.request('DELETE', endpoint, json={'confirm':True, 'expected_version':before['version']}).status_code == 404
    with db.SessionLocal() as session:
        session.get(db.InboxItemRecord, item_id).extracted_text = 'UniqueCoconut updated document.'
        session.commit()
    assert client.request('DELETE', endpoint, json={'confirm':True, 'expected_version':before['version']}).status_code == 409
    current = note(client, item_id)
    result = client.request('DELETE', endpoint, json={'confirm':True, 'expected_version':current['version']})
    assert result.status_code == 200, result.text
    assert result.json()['verification']['status'] == 'verified'
    assert client.get(f'/api/items/{item_id}').status_code == 404
    assert client.get(f'/api/items/{other}').status_code == 200
    assert client.get('/api/items?q=UniqueCoconut').json() == []
    if relative:
        assert not (tmp_path / 'uploads' / relative).exists()
    with db.SessionLocal() as session:
        assert session.scalar(select(db.AssistantEmbeddingRecord)) is None


def note(client, item):
    response = client.get('/api/assistant/notes/' + str(item))
    assert response.status_code == 200
    return response.json()


def test_edit_updates_all_views_category_search_and_embeddings(assistant_env):
    client, app, db = assistant_env
    saved = capture(client, 'UniqueMango original fact.', capture_category='study')
    item = saved['source_item_id']; before = note(client, item)
    with db.SessionLocal() as session:
        owner = client.get('/api/auth/me').json()['id']
        session.add(db.AssistantEmbeddingRecord(owner_user_id=owner, fingerprint='old', model='fake', vector_json='[1]'))
        session.commit()
    response = client.put(f'/api/assistant/notes/{item}', json={'text':'UniquePapaya revised fact.',
        'title':'Revised title', 'category':'work', 'expected_version':before['version']})
    assert response.status_code == 200, response.text
    assert response.json()['created_at'] == before['created_at']
    assert client.get(f'/api/items/{item}').json()['raw_text'] == 'UniquePapaya revised fact.'
    assert client.get('/api/assistant/messages').json()[0]['text'] == 'UniquePapaya revised fact.'
    assert client.get('/api/assistant/messages').json()[0]['note_category'] == 'work'
    assert 'UniquePapaya' in client.get('/api/assistant/activity').text
    assert 'UniqueMango' not in client.get('/api/assistant/activity').text
    assert client.get('/api/items?q=UniquePapaya').json()[0]['id'] == item
    assert client.get('/api/writing/notes?category=work').json()[0]['id'] == item
    from app.retrieval import assistant_memory
    db.set_current_owner_id(owner)
    docs, _ = assistant_memory.retrieve('UniquePapaya')
    db.set_current_owner_id(None)
    assert any(d['item_id'] == item and 'UniquePapaya' in d['text'] for d in docs)
    with db.SessionLocal() as session:
        assert session.scalar(select(db.AssistantEmbeddingRecord)) is None
        assert session.get(db.AssistantExchangeRecord, saved['id']).user_text == 'UniqueMango original fact.'
    stale = client.put(f'/api/assistant/notes/{item}', json={'text':'Stale edit', 'expected_version':before['version']})
    assert stale.status_code == 409
    db.engine.dispose()
    with TestClient(app) as reopened:
        assert note(reopened, item)['raw_text'] == 'UniquePapaya revised fact.'


def test_delete_preserves_tasks_commitments_and_historical_messages(assistant_env):
    client, app, db = assistant_env
    saved = capture(client, 'Need to send UniqueDurian tomorrow.')
    other = capture(client, 'UniqueLychee unrelated note.')
    item = saved['source_item_id']; current = note(client, item)
    client.post('/api/analyze')
    current = note(client, item)  # Analysis may update the canonical title.
    commitments = client.get('/api/assistant/commitments').json()
    tasks = client.get('/api/tasks').json()
    assert tasks and commitments['items']
    result = client.request('DELETE',f'/api/assistant/notes/{item}',json={'confirm':True,'expected_version':current['version']})
    assert result.status_code == 200, result.text
    assert client.get(f'/api/items/{item}').status_code == 404
    assert all(m['id'] != saved['id'] for m in client.get('/api/assistant/messages').json())
    assert 'UniqueDurian' not in str([e for e in client.get('/api/assistant/activity').json()['items'] if e['detail']=='Saved capture'])
    assert client.get('/api/items?q=UniqueDurian').json() == []
    assert client.get(f"/api/items/{other['source_item_id']}").status_code == 200
    assert len(client.get('/api/tasks').json()) == len(tasks)
    assert len(client.get('/api/assistant/commitments').json()['items']) == len(commitments['items'])
    with db.SessionLocal() as session:
        assert session.get(db.AssistantExchangeRecord,saved['id']).user_text == 'Need to send UniqueDurian tomorrow.'
    db.engine.dispose()
    with TestClient(app) as reopened:
        assert reopened.get(f'/api/items/{item}').status_code == 404
        assert all(m['id'] != saved['id'] for m in reopened.get('/api/assistant/messages').json())


def test_validation_cancel_missing_and_two_user_isolation(assistant_env):
    client, app, db = assistant_env
    client.post('/api/auth/dev-login',json={'email':'one@example.com'})
    item = capture(client,'Owner one private note.')['source_item_id']; before = note(client,item)
    assert client.put(f'/api/assistant/notes/{item}',json={'text':'  ','expected_version':before['version']}).status_code == 422
    assert client.request('DELETE',f'/api/assistant/notes/{item}',json={'confirm':False,'expected_version':before['version']}).status_code == 400
    assert note(client,item)['version'] == before['version']
    with TestClient(app) as other:
        other.post('/api/auth/dev-login',json={'email':'two@example.com'})
        assert other.get(f'/api/assistant/notes/{item}').status_code == 404
        assert other.put(f'/api/assistant/notes/{item}',json={'text':'attack','expected_version':before['version']}).status_code == 404
        assert other.request('DELETE',f'/api/assistant/notes/{item}',json={'confirm':True,'expected_version':before['version']}).status_code == 404
    assert client.get('/api/assistant/notes/999999').status_code == 404


def test_conflict_includes_category_changes_and_preserves_omitted_category(assistant_env):
    client, _, _ = assistant_env
    item = capture(client,'A stable note.',capture_category='study')['source_item_id']; old = note(client,item)
    client.put(f'/api/writing/notes/{item}/category',json={'category':'work'})
    assert client.request('DELETE',f'/api/assistant/notes/{item}',json={'confirm':True,'expected_version':old['version']}).status_code == 409
    current = note(client,item)
    response = client.put(f'/api/assistant/notes/{item}',json={'text':'Updated content','expected_version':current['version']})
    assert response.status_code == 200 and response.json()['category'] == 'work'


def test_simultaneous_edits_cannot_both_overwrite_same_version(assistant_env):
    from concurrent.futures import ThreadPoolExecutor
    client, _, _ = assistant_env
    item = capture(client,'Concurrent note.')['source_item_id']; old = note(client,item)
    def edit(text):
        return client.put(f'/api/assistant/notes/{item}',json={'text':text,'expected_version':old['version']}).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(edit,['First edit','Second edit']))
    assert sorted(statuses) == [200,409]


def test_failed_transaction_does_not_change_note_or_category(assistant_env, monkeypatch):
    client, _, db = assistant_env
    item = capture(client,'Original transaction note.',capture_category='study')['source_item_id']; before = note(client,item)
    original = db.SessionLocal
    def broken_session():
        session = original()
        session.commit = lambda: (_ for _ in ()).throw(RuntimeError('simulated commit failure'))
        return session
    with monkeypatch.context() as patch:
        patch.setattr(db,'SessionLocal',broken_session)
        with TestClient(client.app,raise_server_exceptions=False) as checking:
            response = checking.put(f'/api/assistant/notes/{item}',json={
                'text':'Must roll back','category':'work','expected_version':before['version']})
            assert response.status_code == 500
    assert note(client,item)['raw_text'] == before['raw_text']
    assert note(client,item)['category'] == 'study'


def test_edited_old_note_is_retrievable_beyond_former_document_limit(assistant_env):
    from app.retrieval import assistant_memory
    client, _, db = assistant_env
    item = capture(client,'OldCashew original content.')['source_item_id']; old = note(client,item)
    owner = client.get('/api/auth/me').json()['id']
    with db.SessionLocal() as session:
        session.add_all([db.InboxItemRecord(owner_user_id=owner,item_type='text',raw_text=f'Other record {i}',
            processing_status='ready',created_at='2099-01-01T00:00:00+00:00') for i in range(410)])
        session.commit()
    assert client.put(f'/api/assistant/notes/{item}',json={'text':'RevisedPecan saved fact.',
        'expected_version':old['version']}).status_code == 200
    db.set_current_owner_id(owner)
    try:
        evidence, _ = assistant_memory.retrieve('RevisedPecan')
        assert any(d['item_id'] == item for d in evidence)
    finally:
        db.set_current_owner_id(None)
