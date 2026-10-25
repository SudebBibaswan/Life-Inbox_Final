"""Conversational memory acceptance: evidence relevance comes before fluency."""
from types import SimpleNamespace

import pytest

from tests.test_assistant import assistant_env, capture, update

QUESTION = 'When have I planned to play PlayStation 5 with my dad?'
NO_MATCH = "I couldn't find a saved plan for playing PlayStation 5 with your dad."
INTERNAL = ('Historical source', 'Current user-confirmed records', 'State:', 'Due:', 'Kind:', 'Saved facts:', 'Verified', 'From your saved information')


def assert_clean(result):
    assert len(result['reply']) <= 320
    assert '\n' not in result['reply']
    assert not any(label in result['reply'] for label in INTERNAL)


def test_missing_event_does_not_dump_statistics_or_demo(assistant_env):
    client, _, _ = assistant_env
    capture(client, 'I have planned to revise for my statistics quiz on Friday.')
    capture(client, 'I have a Life Inbox demo with my team tomorrow.')
    result = capture(client, QUESTION, intent='ask')
    assert result['reply'] == NO_MATCH
    assert result['citations'] == []
    assert_clean(result)


@pytest.mark.parametrize('note,expected', [
    ('I plan to play PlayStation 5 with my dad on Saturday.', 'You planned to play PlayStation 5 with your dad on Saturday.'),
    ('Play PS5 with Dad on Saturday.', 'You planned to play PlayStation 5 with your dad on Saturday.'),
    ('I plan to play PlayStation 5 with my dad.', 'I found your plan to play PlayStation 5 with your dad, but no date was saved.'),
    ('I want to play PlayStation 5 with Dad someday.', 'I found that you want to play PlayStation 5 with your dad, but no date was saved.'),
])
def test_date_or_missing_detail_is_supported_by_matching_event(assistant_env, note, expected):
    client, _, _ = assistant_env
    source = capture(client, note)
    result = capture(client, QUESTION, intent='ask')
    assert result['reply'] == expected
    assert result['citations'][0]['item_id'] == source['source_item_id']
    assert_clean(result)


def test_relevant_event_beats_statistics_and_duplicate_records(assistant_env):
    client, _, _ = assistant_env
    capture(client, 'I have planned to revise for my statistics quiz with Dad on Friday.')
    for _ in range(3):
        capture(client, 'I plan to play PlayStation 5 with my dad on Saturday.')
    result = capture(client, QUESTION, intent='ask')
    assert result['reply'] == 'You planned to play PlayStation 5 with your dad on Saturday.'
    assert len(result['citations']) == 1 and result['reply'].count('Saturday') == 1
    assert_clean(result)


@pytest.mark.parametrize('note', [
    'I plan to buy a PlayStation 5 for Dad on Friday.',
    'I plan to play PlayStation 5 with Mom on Friday.',
    'Dad planned the Life Inbox demo on Friday.',
])
def test_subject_action_and_relationship_must_match(assistant_env, note):
    client, _, _ = assistant_env
    capture(client, note)
    assert capture(client, QUESTION, intent='ask')['reply'] == NO_MATCH


def test_a_completed_event_is_not_a_future_commitment(assistant_env):
    client, _, _ = assistant_env
    capture(client, 'I played PlayStation 5 with my dad last Saturday.')
    result = capture(client, QUESTION, intent='ask')
    assert 'past mention' in result['reply'] and 'no saved future plan' in result['reply']
    assert_clean(result)
    past = capture(client, 'When did I play PlayStation 5 with my dad?', intent='ask')
    assert past['reply'] == 'You played PlayStation 5 with your dad last Saturday.'


def test_general_knowledge_in_explicit_memory_mode_and_unsupported_chat_mode(assistant_env):
    client, _, _ = assistant_env
    result = capture(client, 'Explain how photosynthesis works.', intent='ask')
    assert result['reply'] == "That question is outside your saved personal memory. Try asking me about something you've saved."
    assert not result['citations']
    # This repository has no general-chat mode. Never silently route an unknown
    # mode to capture or claim a general-chat provider capability exists.
    response = client.post('/api/assistant/messages', json={'text':'Explain photosynthesis.', 'intent':'chat', 'request_key':'unknown-chat-mode'})
    assert response.status_code == 422
    assert client.get('/api/items').json() == []


@pytest.mark.parametrize('question,note,fragment', [
    ('When is my dentist appointment?', 'My dentist appointment is on 2030-03-12.', '2030-03-12'),
    ('Where is my passport?', 'My passport is in the desk drawer.', 'desk drawer'),
    ('Who am I playing tennis with?', 'I plan to play tennis with Meera on Sunday.', 'Meera'),
    ('What book did Meera recommend?', 'Meera recommended the book Designing Interfaces.', 'Designing Interfaces'),
])
def test_question_details_work_for_other_entities(assistant_env, question, note, fragment):
    client, _, _ = assistant_env
    capture(client, note)
    result = capture(client, question, intent='ask')
    assert fragment in result['reply'] and result['citations']
    assert_clean(result)


def test_irrelevant_date_in_same_note_is_not_used(assistant_env):
    client, _, _ = assistant_env
    capture(client, 'Statistics quiz on Friday. I plan to play PlayStation 5 with Dad on Saturday.')
    result = capture(client, QUESTION, intent='ask')
    assert 'Saturday' in result['reply'] and 'Friday' not in result['reply']


def test_edited_and_deleted_event_does_not_return_stale_answer(assistant_env):
    client, _, _ = assistant_env
    saved = capture(client, 'I plan to play PlayStation 5 with Dad on Saturday.')
    assert 'Saturday' in capture(client, QUESTION, intent='ask')['reply']
    assert client.put(f"/api/items/{saved['source_item_id']}", json={'raw_text':'I plan to play PlayStation 5 with Dad on Sunday.'}).status_code == 200
    result = capture(client, QUESTION, intent='ask')
    assert 'Sunday' in result['reply'] and 'Saturday' not in result['reply']
    assert client.delete(f"/api/items/{saved['source_item_id']}").status_code == 204
    assert capture(client, QUESTION, intent='ask')['reply'] == NO_MATCH


def test_semantic_similarity_alone_cannot_admit_unrelated_notes(assistant_env, monkeypatch):
    from app import assistant_ai as ai
    client, _, _ = assistant_env
    capture(client, 'Statistics quiz Friday. Life Inbox demo tomorrow.')
    monkeypatch.setattr(ai, 'credentials', lambda _: ai.Credentials('fake', 'fake', 1, 9999999999))
    monkeypatch.setattr(ai, 'client', lambda _: SimpleNamespace(embeddings=SimpleNamespace(create=lambda **kw:
        SimpleNamespace(data=[SimpleNamespace(index=i, embedding=[1.,0.]) for i in range(len(kw['input']))], usage=None))))
    monkeypatch.setattr(ai, 'generate', lambda *a: pytest.fail('No relevant evidence should reach generation'))
    assert capture(client, QUESTION, intent='ask')['reply'] == NO_MATCH


def test_provider_failure_is_safe_concise_and_not_a_verification_claim(assistant_env, monkeypatch):
    from app import assistant_ai as ai
    client, _, _ = assistant_env
    capture(client, 'I plan to play PlayStation 5 with Dad on Saturday.')
    monkeypatch.setattr(ai, 'credentials', lambda _: object())
    monkeypatch.setattr(ai, 'client', lambda _: (_ for _ in ()).throw(TimeoutError()))
    monkeypatch.setattr(ai, 'generate', lambda *a: (_ for _ in ()).throw(TimeoutError()))
    result = capture(client, QUESTION, intent='ask')
    assert result['reply'] == 'You planned to play PlayStation 5 with your dad on Saturday.'
    assert result['meta'].get('verification', {}).get('status') != 'verified'
    assert_clean(result)


def test_multiple_dates_are_not_silently_resolved_by_rank(assistant_env):
    client, _, _ = assistant_env
    capture(client, 'I plan to play PlayStation 5 with Dad on Saturday.')
    capture(client, 'I plan to play PlayStation 5 with Dad on Sunday.')
    result = capture(client, QUESTION, intent='ask')
    assert 'Saturday' in result['reply'] and 'Sunday' in result['reply']
    assert len(result['citations']) == 2
    assert_clean(result)


def test_cancelled_or_negated_plan_is_not_presented_as_confirmed(assistant_env):
    client, _, _ = assistant_env
    capture(client, 'I will not play PlayStation 5 with Dad on Saturday.')
    result = capture(client, QUESTION, intent='ask')
    assert 'not an active plan' in result['reply'] and 'You planned' not in result['reply']


def test_model_confidence_cannot_veto_a_saved_date_or_invent_one(assistant_env, monkeypatch):
    from app import assistant_ai as ai
    client, _, _ = assistant_env
    capture(client, 'I plan to play PlayStation 5 with Dad on Saturday.')
    monkeypatch.setattr(ai, 'credentials', lambda _: object())
    monkeypatch.setattr(ai, 'client', lambda _: (_ for _ in ()).throw(TimeoutError()))
    monkeypatch.setattr(ai, 'generate', lambda *a: ai.AnswerResult(answer='There is no plan.', citation_ids=[], insufficient=True))
    assert capture(client, QUESTION, intent='ask')['reply'].endswith('on Saturday.')
    def invented(value, schema, instructions, data):
        return ai.AnswerResult(answer='You planned to play PlayStation 5 with your dad on Sunday.',
            citation_ids=[data['evidence'][0]['id']], insufficient=False)
    monkeypatch.setattr(ai, 'generate', invented)
    assert capture(client, QUESTION, intent='ask')['reply'].endswith('on Saturday.')


def test_valid_model_sentence_is_used_without_dumping_fact_lists(assistant_env, monkeypatch):
    from app import assistant_ai as ai
    client, _, _ = assistant_env
    capture(client, 'I plan to play PlayStation 5 with Dad on Saturday.')
    monkeypatch.setattr(ai, 'credentials', lambda _: object())
    monkeypatch.setattr(ai, 'client', lambda _: (_ for _ in ()).throw(TimeoutError()))
    def generate(value, schema, instructions, data):
        return ai.AnswerResult(answer='You planned to play PlayStation 5 with your dad on Saturday.',
            citation_ids=[data['evidence'][0]['id']], insufficient=False)
    monkeypatch.setattr(ai, 'generate', generate)
    result = capture(client, QUESTION, intent='ask')
    assert result['mode'] == 'ask_live'
    assert_clean(result)
    from app.retrieval import answer_quality as quality
    doc = {'answer_content':'I plan to play PlayStation 5 with Dad on Saturday.'}
    assert not quality.valid_response(quality.question(QUESTION), doc,
        'You played PlayStation 5 with Dad on Saturday.', 'Saturday')


@pytest.mark.parametrize('question,note,missing', [
    ('Where is my passport?', 'My passport needs renewal.', 'no location was saved'),
    ('Who am I playing tennis with?', 'I plan to play tennis on Sunday.', 'no person was saved'),
])
def test_relevant_event_with_missing_non_date_detail(assistant_env, question, note, missing):
    client, _, _ = assistant_env
    capture(client, note)
    result = capture(client, question, intent='ask')
    assert missing in result['reply'] and len(result['citations']) == 1
    assert_clean(result)


def test_explicitly_excluded_weekday_is_not_a_saved_date(assistant_env):
    client, _, _ = assistant_env
    capture(client, 'I plan to play PlayStation 5 with Dad, not on Saturday.')
    result = capture(client, QUESTION, intent='ask')
    assert 'no date was saved' in result['reply'] and 'on Saturday' not in result['reply']


def test_model_cannot_remove_negation(assistant_env, monkeypatch):
    from app import assistant_ai as ai
    client, _, _ = assistant_env
    capture(client, 'Acme invoice is not paid.')
    monkeypatch.setattr(ai, 'credentials', lambda _: object())
    monkeypatch.setattr(ai, 'client', lambda _: (_ for _ in ()).throw(TimeoutError()))
    def generate(value, schema, instructions, data):
        return ai.AnswerResult(answer='Acme invoice is paid.', citation_ids=[data['evidence'][0]['id']], insufficient=False)
    monkeypatch.setattr(ai, 'generate', generate)
    result = capture(client, 'Acme invoice?', intent='ask')
    assert result['reply'] == 'Acme invoice is not paid.'


def test_status_question_still_matches_its_subject_after_an_edit(assistant_env):
    client, _, _ = assistant_env
    saved = capture(client, 'Acme invoice remains unpaid.')
    assert capture(client, 'Which receivables remain?', intent='ask')['citations']
    client.put(f"/api/items/{saved['source_item_id']}", json={'raw_text':'Acme invoice was paid yesterday.'})
    result = capture(client, 'Which receivables remain?', intent='ask')
    assert result['reply'] == 'Acme invoice was paid yesterday.'
    assert 'unpaid' not in result['reply'] and len(result['citations']) == 1
