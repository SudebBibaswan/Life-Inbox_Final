"""Deterministic harness checks; fake providers and isolated application data only."""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app import harness
from tests.test_assistant import assistant_env, capture, update


@pytest.mark.parametrize("status,code,category,attempts", [
    (401, "", "authentication", 1), (403, "", "permission", 1),
    (429, "insufficient_quota", "quota", 1), (429, "quota_exhausted", "quota", 1),
    (429, "", "rate_limit", 2), (503, "", "unavailable", 2),
    (400, "api_key_invalid", "authentication", 1), (400, "", "invalid_request", 1),
])
def test_recovery_distinguishes_failures_and_bounds_retries(monkeypatch, caplog, status, code, category, attempts):
    class ProviderError(Exception):
        status_code = status
        body = {"code": code, "message": "PRIVATE NOTE sk-do-not-log"}
    calls, sleeps = [], []
    monkeypatch.setattr(harness.time, "sleep", sleeps.append)
    def fail():
        calls.append(1)
        raise ProviderError("PRIVATE NOTE sk-do-not-log")
    with pytest.raises(harness.ProviderFailure) as caught:
        harness.provider_call("test_generation", fail)
    assert caught.value.failure.category == category
    assert len(calls) == attempts and len(sleeps) == attempts - 1
    assert "PRIVATE NOTE" not in caplog.text and "sk-do-not-log" not in caplog.text


def test_timeout_recovers_but_malformed_output_is_not_retried(monkeypatch):
    monkeypatch.setattr(harness.time, "sleep", lambda _: None)
    calls = []
    def eventually():
        calls.append(1)
        if len(calls) == 1:
            raise TimeoutError()
        return "checked"
    assert harness.provider_call("test_generation", eventually) == "checked" and len(calls) == 2
    with pytest.raises(harness.ProviderFailure) as error:
        harness.provider_call("test_generation", lambda: (_ for _ in ()).throw(ValueError("bad JSON")))
    assert error.value.failure.category == "malformed_response"


def test_persistence_verifier_does_not_trust_write_return_value():
    assert harness.verify_saved(lambda _: {"status": "open"}, 1, {"status": "open"})["status"] == "verified"
    with pytest.raises(HTTPException) as error:
        harness.verify_saved(lambda _: {"status": "proposed"}, 1, {"status": "open"})
    assert error.value.status_code == 500
    with pytest.raises(HTTPException):
        harness.verify_deleted(lambda _: {"id": 1}, 1)


@pytest.mark.parametrize("text,timing,due", [
    ("Call Meera", None, "2030-01-01"),
    ("Call Meera sometime", "sometime", "2030-01-01"),
    ("Call Meera Friday", "Friday", "2030-01-01"),
    ("Call Meera", "2030-01-01", "2030-01-01"),
])
def test_unstated_or_ambiguous_deadline_stays_undated(text, timing, due):
    result = harness.check_proposal({"title": text, "kind": "commitment", "due_on": due,
        "timing_text": timing, "details": {"evidence": text}}, text)
    assert result["due_on"] is None and result["details"]["clarification"]
    assert result["details"]["verification"]["status"] == "needs_review"


def test_explicit_date_and_invalid_evidence():
    text = "Call Meera on 2030-01-01"
    result = harness.check_proposal({"title": text, "kind": "commitment", "due_on": "2030-01-01",
        "timing_text": "2030-01-01", "details": {"evidence": text}}, text)
    assert result["due_on"] == "2030-01-01"
    with pytest.raises(ValueError):
        harness.check_proposal({"title": "Invented", "details": {"evidence": "Made up"}}, text)


def test_grounded_quotes_interpretations_unknowns_and_fabricated_sources(assistant_env, monkeypatch):
    from app import assistant_ai as ai
    client, _, _ = assistant_env
    saved = capture(client, "Acme invoice is unpaid.")
    monkeypatch.setattr(ai, "credentials", lambda _: object())
    # Avoid embeddings in this test; lexical evidence still carries current source versions.
    monkeypatch.setattr(ai, "client", lambda _: (_ for _ in ()).throw(ValueError("no embeddings")))
    def answer(value, schema, instructions, data):
        source = next(d for d in data["evidence"] if d["item_id"] == saved["source_item_id"])
        return ai.AnswerResult(answer="I sent a reminder!", citation_ids=[source["id"]], insufficient=False,
            facts=[{"quote": "Acme invoice is unpaid.", "citation_id": source["id"]}],
            interpretations=[{"text": "You may want to follow up.", "citation_ids": [source["id"]]}],
            unknowns=["When would you like to follow up?"])
    monkeypatch.setattr(ai, "generate", answer)
    result = capture(client, "Acme invoice?", intent="ask")
    assert result['reply'] == 'Acme invoice is unpaid.'
    assert 'I sent' not in result['reply'] and '\n' not in result['reply']
    assert result["meta"]["verification"]["status"] == "needs_review"
    assert result["citations"][0]["item_id"] == saved["source_item_id"]
    def fabricated_action(value, schema, instructions, data):
        cid = data['evidence'][0]['id']
        return ai.AnswerResult(answer='Action', citation_ids=[cid], insufficient=False,
            interpretations=[{'text':'I have sent the invoice.', 'citation_ids':[cid]}])
    monkeypatch.setattr(ai, 'generate', fabricated_action)
    blocked = capture(client, 'Acme invoice?', intent='ask')
    assert blocked['mode'] == 'ask_local' and 'I have sent' not in blocked['reply']
    monkeypatch.setattr(ai, "generate", lambda *a: ai.AnswerResult(answer="A fake date", citation_ids=["foreign-id"], insufficient=False))
    rejected = capture(client, "Acme invoice?", intent="ask")
    assert rejected["mode"] == "ask_local" and "A fake date" not in rejected["reply"]
    assert rejected["meta"]["recovery"]["category"] == "malformed_response"


def test_unknown_information_does_not_create_records(assistant_env):
    client, _, _ = assistant_env
    response = capture(client, "What is my passport number?", intent="ask")
    assert not response["citations"] and "couldn't find a saved record" in response["reply"]
    assert response["meta"]["verification"]["status"] == "needs_review"
    assert client.get('/api/items').json() == []
    assert client.get('/api/assistant/commitments').json()['items'] == []


def test_missing_dates_duplicate_retry_review_rejection_and_readback(assistant_env):
    client, _, _ = assistant_env
    key = "same-harness-request"
    payload = {"text": "Send the Acme quote Friday", "request_key": key}
    first = client.post('/api/assistant/messages', json=payload)
    assert first.status_code == 200
    assert client.post('/api/assistant/messages', json=payload).json()['id'] == first.json()['id']
    capture(client, payload["text"])
    items = client.get('/api/assistant/commitments').json()['items']
    assert len(items) == 1 and items[0]['due_on'] is None
    assert items[0]['details']['verification']['status'] == 'needs_review'
    assert update(client, items[0], status='completed').status_code == 409
    rejected = update(client, items[0], status='cancelled')
    assert rejected.json()['verification']['status'] == 'verified'
    assert rejected.json()['details']['verification']['status'] == 'rejected'
    capture(client, 'Call Meera')
    proposal = next(i for i in client.get('/api/assistant/commitments').json()['items'] if i['status'] == 'proposed')
    approved = update(client, proposal, status='open', due_on='2030-01-02')
    assert approved.status_code == 200 and approved.json()['verification']['status'] == 'verified'
    persisted = client.get(f"/api/assistant/commitments/{proposal['id']}").json()
    assert persisted['due_on'] == '2030-01-02' and persisted['status'] == 'open'
    assert persisted['details']['review_history'][-1]['previous']['status'] == 'proposed'
    stale = update(client, persisted, title='Stale change', expected_version=proposal['updated_at'])
    assert stale.status_code == 409


def test_changed_source_blocks_proposal_approval_and_stales_prior_answer(assistant_env):
    client, _, _ = assistant_env
    saved = capture(client, 'Send the Acme invoice tomorrow')
    proposal = client.get('/api/assistant/commitments').json()['items'][0]
    answer = capture(client, 'Acme invoice?', intent='ask')
    item = saved['source_item_id']
    assert client.put(f'/api/items/{item}', json={'raw_text': 'Acme invoice was paid.'}).status_code == 200
    changed_proposal = client.get(f"/api/assistant/commitments/{proposal['id']}").json()
    assert changed_proposal['details']['source_changed'] is True
    assert update(client, proposal, status='open').status_code == 409
    messages = client.get('/api/assistant/messages').json()
    historical = next(m for m in messages if m['id'] == answer['id'])
    assert historical['meta']['stale_evidence'] and 'tomorrow' not in historical['reply']
    assert 'tomorrow' not in str([e.get('reply') for e in client.get('/api/assistant/activity').json()['items']])
    current = capture(client, 'Acme invoice?', intent='ask')
    assert 'was paid' in current['reply'] and 'tomorrow' not in current['reply']


def test_deletion_invalidates_vectors_and_answers_without_touching_other_owner(assistant_env):
    from sqlalchemy import select
    client, _, db = assistant_env
    saved = capture(client, 'UniqueGuava storage location is shelf seven.')
    answer = capture(client, 'UniqueGuava storage?', intent='ask')
    owner = client.get('/api/auth/me').json()['id']
    client.post('/api/auth/dev-login', json={'email': 'other-harness@example.com'})
    other = client.get('/api/auth/me').json()['id']
    with db.SessionLocal() as session:
        for oid in (owner, other):
            session.add(db.AssistantEmbeddingRecord(owner_user_id=oid, model='fake', fingerprint=f'{oid}', vector_json='[1]'))
        session.commit()
    assert client.get('/api/assistant/memory-quality').json()['total'] == 0
    assert client.get('/api/assistant/daily-review').json()['entries'] == []
    assert client.delete(f"/api/items/{saved['source_item_id']}").status_code == 404
    # Local owner can access only their own original records after logging out.
    client.post('/api/auth/logout')
    assert client.delete(f"/api/items/{saved['source_item_id']}").status_code == 204
    historical = next(m for m in client.get('/api/assistant/messages').json() if m['id'] == answer['id'])
    assert historical['meta']['stale_evidence'] and not historical['citations']
    with db.SessionLocal() as session:
        remaining = list(session.scalars(select(db.AssistantEmbeddingRecord)))
        assert len(remaining) == 1 and remaining[0].owner_user_id == other


def test_tasks_reminders_sessions_enter_retrieval_and_daily_review(assistant_env):
    client, _, _ = assistant_env
    capture(client, 'Submit UniqueLychee assignment tomorrow')
    assert client.post('/api/analyze').status_code == 200
    task = client.get('/api/tasks').json()[0]
    reminder = client.post(f"/api/tasks/{task['id']}/reminder", json={'reminder_at': '2020-01-02'})
    assert reminder.status_code == 200
    answer = capture(client, 'UniqueLychee reminder?', intent='ask')
    assert any(c.get('task_id') == task['id'] for c in answer['citations'])
    review = client.get('/api/assistant/daily-review').json()
    assert any(e.get('task_id') == task['id'] and '2020-01-02' in e['reason'] for e in review['entries'])
    assert review['suggestions_to_review'] >= 1
    proposal = client.get('/api/assistant/commitments').json()['items'][0]
    assert update(client, proposal, status='open').status_code == 200
    plan = client.post('/api/day/preview', json={'day': '2030-01-02', 'start_time': '10:00',
        'timezone_name': 'UTC', 'available_minutes': 30}).json()
    confirmed = client.post('/api/day/confirm', json={k: plan[k] for k in ('window_start','timezone_name','available_minutes','blocks')})
    assert confirmed.status_code == 200 and confirmed.json()['verification']['status'] == 'verified'
    sessions = confirmed.json()['sessions']
    assert len(sessions) == 1
    repeated = client.post('/api/day/confirm', json={k: plan[k] for k in ('window_start','timezone_name','available_minutes','blocks')})
    assert repeated.status_code == 409 and len(client.get('/api/day').json()['sessions']) == 1
    answer = capture(client, 'UniqueLychee work session?', intent='ask')
    assert any(c.get('session_id') == sessions[0]['id'] for c in answer['citations'])


def test_memory_quality_is_sourced_and_read_only(assistant_env):
    client, _, _ = assistant_env
    for text in ('Acme invoice is paid.', 'Acme invoice is not paid.', 'The library book is on shelf three.', 'The library book is on shelf three.'):
        capture(client, text)
    before = client.get('/api/items').json()
    quality = client.get('/api/assistant/memory-quality').json()
    assert {s['kind'] for s in quality['suggestions']} >= {'possible_conflict', 'potential_duplicate'}
    assert all(len(s['sources']) == 2 and s['verification']['status'] == 'needs_review' for s in quality['suggestions'])
    assert before == client.get('/api/items').json()


def test_false_write_success_is_detected_at_route(assistant_env, monkeypatch):
    client, _, db = assistant_env
    capture(client, 'Call Meera tomorrow')
    item = client.get('/api/assistant/commitments').json()['items'][0]
    monkeypatch.setattr(db, 'update_commitment', lambda record_id, changes: {**item, **changes})
    result = update(client, item, status='open')
    assert result.status_code == 500 and 'could not be verified' in result.json()['detail']
    assert client.get(f"/api/assistant/commitments/{item['id']}").json()['status'] == 'proposed'


@pytest.mark.parametrize("provider", ["openai", "gemini"])
@pytest.mark.parametrize("status,code,category,count", [(401, '', 'authentication', 1),
    (429, 'insufficient_quota', 'quota', 1), (504, '', 'unavailable', 2)])
def test_provider_failures_keep_original_and_disclose_local_recovery(assistant_env, monkeypatch, provider, status, code, category, count):
    from app import assistant_ai as ai
    client, _, _ = assistant_env
    calls = []
    class Error(Exception):
        status_code = status
        body = {"code": code}
    def parse(**kwargs):
        calls.append(1)
        raise Error("PRIVATE provider content")
    monkeypatch.setattr(harness.time, 'sleep', lambda _: None)
    monkeypatch.setattr(ai, 'credentials', lambda _: ai.Credentials('fake-private-key', 'fake-model', 1, 9999999999, provider=provider))
    monkeypatch.setattr(ai, 'client', lambda _: SimpleNamespace(responses=SimpleNamespace(parse=parse)))
    result = capture(client, 'Call Meera tomorrow')
    assert result['mode'] == 'capture_local' and result['source_item_id']
    assert result['meta']['recovery']['category'] == category and len(calls) == count
    assert result['meta']['recovery']['reduced_functionality'] is True
    assert client.get(f"/api/items/{result['source_item_id']}").json()['raw_text'] == 'Call Meera tomorrow'


def test_note_edits_are_verified_and_can_be_restored_after_review(assistant_env):
    client, _, _ = assistant_env
    saved = capture(client, 'First version of a reference note.')
    path = f"/api/assistant/notes/{saved['source_item_id']}"
    original = client.get(path).json()
    changed = client.put(path, json={'text': 'Second version of a reference note.', 'expected_version': original['version']})
    assert changed.status_code == 200 and changed.json()['verification']['status'] == 'verified'
    current = client.get(path).json()
    assert current['history'][-1]['text'] == original['raw_text']
    restored = client.put(path, json={'text': current['history'][-1]['text'], 'expected_version': current['version']})
    assert restored.status_code == 200 and restored.json()['raw_text'] == original['raw_text']
    assert client.request('DELETE', path, json={'confirm': False, 'expected_version': restored.json()['version']}).status_code == 400


def test_literal_guard_prevents_invented_people_and_amounts():
    with pytest.raises(ValueError):
        harness.check_proposal({'title':'Pay Robert 500', 'kind':'commitment', 'details':{'evidence':'Call Meera'}}, 'Call Meera')


def test_inflight_embeddings_cannot_reinsert_deleted_evidence(assistant_env):
    from sqlalchemy import select
    from app.retrieval.assistant_memory import documents, fingerprint
    client, _, db = assistant_env
    saved = capture(client, 'UniqueKumquat source.')
    owner = client.get('/api/auth/me').json()['id']
    db.set_current_owner_id(owner)
    old_keys = {fingerprint(doc) for doc in documents()}
    db.set_current_owner_id(None)
    assert client.delete(f"/api/items/{saved['source_item_id']}").status_code == 204
    db.set_current_owner_id(owner)
    try:
        with pytest.raises(ValueError):
            db.save_assistant_embeddings('fake', {key: [1.] for key in old_keys}, old_keys)
    finally:
        db.set_current_owner_id(None)
    with db.SessionLocal() as session:
        assert session.scalar(select(db.AssistantEmbeddingRecord)) is None


def test_new_harness_routes_fail_closed_without_owner(assistant_env, monkeypatch):
    client, _, _ = assistant_env
    monkeypatch.setenv('LIFE_INBOX_ENV', 'production')
    for route in ('/api/assistant/memory-quality', '/api/assistant/daily-review'):
        assert client.get(route).status_code == 401


def test_timeout_failure_has_a_distinct_category(monkeypatch):
    monkeypatch.setattr(harness.time, 'sleep', lambda _: None)
    with pytest.raises(harness.ProviderFailure) as error:
        harness.provider_call('test_generation', lambda: (_ for _ in ()).throw(TimeoutError()))
    assert error.value.failure.category == 'timeout'
