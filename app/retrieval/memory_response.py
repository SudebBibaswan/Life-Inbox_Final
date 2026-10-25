"""Short personal-memory answers built only after deterministic relevance checks."""
import re

from app.harness import outcome, recovery
from app.retrieval import answer_quality as quality


def citation(doc):
    return {**{key: doc[key] for key in ('record_type', 'record_id', 'version', 'parent_version', 'task_id', 'session_id') if key in doc},
            'id': doc['id'], 'item_id': doc['item_id'], 'commitment_id': doc['commitment_id'],
            'title': doc['title'], 'excerpt': doc['answer_content'][:300]}


def answer(question, value=None, history=()):
    from app import assistant_ai as ai
    from app.retrieval.assistant_memory import retrieve
    profile = quality.question(question)
    info = {'response_quality': {'version': 2},
            'verification': outcome('needs_review', 'A memory answer is not proof of an external fact or completed action.')}
    if profile.general:
        info['response_quality']['status'] = 'outside_memory'
        return {'answer': "That question is outside your saved personal memory. Try asking me about something you've saved.",
                'citations': [], 'mode': 'ask_local', 'meta': info}
    query = question
    # Context may resolve an otherwise empty pronoun query. Explicit subjects are
    # never diluted with a previous, unrelated question or note.
    if not profile.anchors and history and re.search(r'\b(it|this|that|they|their)\b', question, re.I):
        query += ' ' + history[-1]['text'][:300]
    evidence, retrieval = retrieve(query, value)
    info.update(retrieval)
    if not evidence:
        info['response_quality']['status'] = 'no_match'
        return {'answer': quality.no_match(profile), 'citations': [], 'mode': 'ask_local', 'meta': info}
    doc = evidence[0]
    # Reuse Memory's narrow assertion/negation comparison; ranking alone cannot
    # resolve independent contradictory statements into one personal fact.
    from app.memory_quality import _assertion
    assertion = _assertion(doc['answer_content'])
    if assertion:
        conflicts = [other for other in evidence[1:]
                     if (other_assertion := _assertion(other['answer_content']))
                     and assertion[:2] == other_assertion[:2] and assertion[2] != other_assertion[2]
                     and not (doc.get('record_type') == 'commitment' and
                              doc['record_id'] in other.get('superseded_by', []))]
        if conflicts:
            info['response_quality']['status'] = 'conflicting_evidence'
            return {'answer': 'I found conflicting saved statements about that; check both sources.',
                    'citations': [citation(doc), citation(conflicts[0])], 'mode': 'ask_local', 'meta': info}
    text, status, requested = quality.local_answer(profile, doc)
    mode = 'ask_local'
    info['response_quality']['status'] = status
    # Independent records may describe different dates. Do not choose one as
    # the definitive plan solely because it ranked first. Confirmed corrections
    # supersede their linked historical captures, not unrelated plans.
    if profile.detail == 'when' and status == 'detail_found':
        alternatives = [other for other in evidence if doc.get('record_id') not in other.get('superseded_by', [])]
        dated = [(other, quality.detail(profile, other, other['answer_content'])) for other in alternatives
                 if quality.disposition(other, other['answer_content']) == 'plan']
        dates = list(dict.fromkeys(value for _, value in dated if value))
        if len(dates) > 1:
            text = 'I found saved mentions of this plan for ' + ' and '.join(dates[:3]) + '.' if len(dates) <= 3 else 'I found several saved dates for that plan; check the sources.'
            info['response_quality']['status'] = 'multiple_dates'
            return {'answer': text, 'citations': [citation(other) for other, value in dated if value][:3], 'mode': mode, 'meta': info}
    # Missing detail is a deterministic outcome. A model may not invent a date,
    # location or person to fill it, or relabel a wish as a confirmed commitment.
    if value and status == 'detail_found':
        try:
            result = ai.generate(value, ai.AnswerResult,
                'Answer the exact personal-memory question in one short natural sentence. '
                'Current confirmed commitments and user corrections outrank historical captures. '
                'Use only the supplied clean evidence and requested detail; do not add knowledge or take actions. '
                'Preserve wishes, tentative plans and past events as such. Never claim a commitment was confirmed unless the evidence says so. '
                'Return the source ID in citation_ids. Do not print field names, source dumps, diagnostic labels or verification claims. '
                'The required_detail must appear unchanged when supplied. Additional fact/interpretation lists can be empty.',
                {'question': question, 'evidence': [{'id': doc['id'], 'item_id': doc['item_id'], 'text': doc['answer_content'],
                    'requested_detail': requested, 'disposition': quality.disposition(doc, doc['answer_content'])}],
                 'required_detail': requested})
            if result.insufficient or result.citation_ids != [doc['id']] or not quality.valid_response(profile, doc, result.answer, requested if profile.detail != 'what' else ''):
                raise ValueError('Answer did not pass relevance and response checks')
            text, mode = result.answer.strip(), 'ask_live'
        except Exception as error:
            info['recovery'] = recovery(error, 'A short answer from the matching saved record is shown.')
    # The local formatter has the same public-output boundaries as generation.
    # If source text itself looks like an internal dump, do not echo it.
    if len(text) > 320 or quality.INTERNAL.search(text):
        text = 'I found a matching saved record; open its source to check the details.'
        info['response_quality']['status'] = 'limited_answer'
    return {'answer': text, 'citations': [citation(doc)], 'mode': mode, 'meta': info}
