"""Deterministic relevance, requested-detail and response checks for personal recall.

Similarity ranks candidates; it is never proof that a candidate answers a question.
Only clean source content enters these checks, not synthetic indexing metadata.
"""
import re
from dataclasses import dataclass

STOP = set("a an the i me my mine you your we our have has had am is are was were be been being do does did when where who what which how why can could would should will shall to of for with from in on at by about and or but that this it its they them their her him please tell show find found saved save memory information note notes record records planned plan plans planning want wanted like someday date time day question again yet still no not don't couldn't reminder reminders session sessions work due deadline".split())
STOP.update({'more', 'details', 'detail', 'summary', 'summarize', 'remain'})
ALIASES = {
    'father': 'dad', 'daddy': 'dad', 'mother': 'mom', 'mum': 'mom',
    'playing': 'play', 'played': 'play', 'plays': 'play',
    'meeting': 'meet', 'met': 'meet', 'calling': 'call', 'called': 'call',
    'recommended': 'recommend', 'recommendation': 'recommend', 'recommends': 'recommend',
    'receivables': 'invoice', 'receivable': 'invoice', 'invoices': 'invoice',
    'payment': 'invoice', 'payments': 'invoice', 'owed': 'invoice',
    'remains': 'remain', 'remaining': 'remain', 'deadlines': 'deadline', 'appointments': 'appointment',
}
ACTIONS = {'play', 'meet', 'call', 'buy', 'visit', 'send', 'submit', 'travel', 'book', 'renew'}
RELATIONS = {'dad', 'mom', 'sister', 'brother', 'wife', 'husband', 'partner'}
INTERNAL = re.compile(r"historical source|current user.confirmed records|state\s*:|due\s*:|kind\s*:|context\s*:|saved facts\s*:|from your saved information|\bverified\s*[·:|]|showing exact excerpts|\b(?:retrieval|embedding)(?:_|\s*:)|source_item_id|record_type|\|", re.I)
DATE = re.compile(r"\b(?:20\d{2}-\d{2}-\d{2}|(?:last |next |this )?(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)|today|tomorrow|yesterday|(?:January|February|March|April|May|June|July|August|September|October|November|December) \d{1,2}(?:,? 20\d{2})?)\b", re.I)


def tokens(text):
    text = re.sub(r"\b(?:ps\s*5|playstation\s*5)\b", 'PlayStation 5', text, flags=re.I)
    text = re.sub(r"['’]s\b", '', text)
    return {ALIASES.get(w, w) for w in re.findall(r'[\w]+', text.casefold())} - STOP


@dataclass(frozen=True)
class Question:
    text: str
    anchors: frozenset
    actions: frozenset
    relations: frozenset
    entities: frozenset
    facet: str
    detail: str
    planning: bool
    general: bool


def question(text):
    words = tokens(text)
    personal = re.search(r'\b(my|i|we|our|saved|notes?|dad|father|mom|mother)\b', text, re.I)
    general = bool(not personal and re.match(r'\s*(?:explain\b|define\b|teach me\b|how (?:does|do) .+ (?:work|function))', text, re.I))
    detail = next((d for d in ('when', 'where', 'who', 'what') if re.search(r'\b' + d + r'\b', text, re.I)), 'what')
    return Question(text, frozenset(words - ACTIONS - RELATIONS), frozenset(words & ACTIONS),
                    frozenset(words & RELATIONS), frozenset().union(*(tokens(name) for name in re.findall(r'\b[A-Z][A-Za-z0-9]*\b', text))),
                    'session' if re.search(r'\bsessions?\b', text, re.I) else 'reminder' if re.search(r'\breminders?\b', text, re.I) else '', detail,
                    bool(re.search(r'\b(plan(?:ned|ning|s)?|going to|will|appointment)\b', text, re.I)), general)


def relevance(profile, content):
    """Require content anchors, expressed actions and family relationships.

    At least two thirds of topic anchors must match; numbers alone do not qualify.
    All explicit action and relationship constraints must match independently of
    embedding similarity. One-word lookups require that word, not a nearest match.
    """
    words = tokens(content)
    if not profile.actions.issubset(words) or not profile.relations.issubset(words) or not profile.entities.issubset(words):
        return 0.0
    anchors = profile.anchors
    if not anchors:
        return 1.0 if profile.actions or profile.relations else 0.0
    matched = anchors & words
    if not matched or (any(not a.isdigit() for a in anchors) and not any(not a.isdigit() for a in matched)):
        return 0.0
    coverage = len(matched) / len(anchors)
    return coverage if coverage >= 2 / 3 else 0.0


def passage(profile, content):
    sentences = [s.strip() for s in re.split(r'(?<=[.!?])\s+|\n+', content) if s.strip()]
    ranked = [(relevance(profile, sentence), index, sentence) for index, sentence in enumerate(sentences)]
    ranked = [r for r in ranked if r[0]]
    if not ranked:
        return ''
    _, index, selected = max(ranked, key=lambda r: (r[0], -r[1]))
    # A clearly referring next sentence may supply a detail, but never borrow a
    # date from an unrelated sentence elsewhere in a multi-event capture.
    if index + 1 < len(sentences) and re.match(r'(?:it|this|that|the plan|the appointment)\b', sentences[index + 1], re.I):
        selected += ' ' + sentences[index + 1]
    return selected


def subject(profile):
    match = re.search(r'\b(?:to\s+)?(play|meet|call|buy|visit|send|submit|travel|book|renew)\b\s+(.+)', profile.text, re.I)
    if not match:
        return ''
    verb, rest = match.groups()
    rest = re.sub(r'[?.!]+$', '', rest).strip()
    rest = re.sub(r'\bmy\b', 'your', rest, flags=re.I)
    rest = re.sub(r'\b(?:dad|father|mom|mother)\b', lambda m: {'father':'dad','mother':'mom'}.get(m[0].lower(), m[0].lower()), rest, flags=re.I)
    rest = re.sub(r'\bwith (dad|mom)\b', r'with your \1', rest, flags=re.I)
    return verb.lower() + ' ' + rest


def no_match(profile):
    activity = subject(profile)
    if profile.planning and activity:
        gerund = {'play':'playing','meet':'meeting','call':'calling','buy':'buying','visit':'visiting',
                  'send':'sending','submit':'submitting','travel':'traveling','book':'booking','renew':'renewing'}
        verb, rest = activity.split(' ', 1)
        reply = f"I couldn't find a saved plan for {gerund[verb]} {rest}."
        if len(reply) <= 280 and '\n' not in reply and not INTERNAL.search(reply):
            return reply
    return "I couldn't find a saved record matching that question."


def disposition(doc, content):
    if re.search(r"\b(?:(?:not|never|won't|can't|cannot)\s+(?:going to\s+)?(?:play|meet|call|buy|visit|send|submit|travel|book|renew)|cancelled|canceled)\b", content, re.I):
        return 'negated'
    if doc.get('status') in {'completed', 'done', 'cancelled', 'dismissed', 'skipped'} or re.search(r'\b(?:i played|we played|i finished|i completed)\b', content, re.I):
        return 'past'
    if re.search(r"\b(?:want(?:ed)? to|wish|would like|someday|idea)\b", content, re.I):
        return 'wish'
    if re.search(r'\b(?:might|maybe|tentative|possibly|could play)\b', content, re.I):
        return 'tentative'
    return 'plan'


def detail(profile, doc, content):
    if profile.detail == 'when':
        if doc.get('date_confirmed') and doc.get('due_on'):
            return doc['due_on']
        if doc.get('record_type') == 'session' and doc.get('starts_at'):
            return doc['starts_at']
        matches = [m for m in DATE.finditer(content) if not re.search(r"\b(?:not|never|no|isn't|wasn't)\s+(?:on\s+)?$", content[max(0, m.start() - 24):m.start()], re.I)]
        if len(matches) > 1:
            between = content[matches[0].end():matches[1].start()]
            join = ' or ' if re.search(r'\bor\b', between, re.I) else ' and ' if re.search(r'\band\b', between, re.I) else None
            if join:
                return matches[0][0] + join + matches[1][0]
        return matches[0][0] if matches else ''
    if profile.detail == 'where':
        for match in re.finditer(r'\b(?:in|at|near|inside|outside)\s+(.+?)(?=[.!?]|\s+on\s+|\s+but\s+|$)', content, re.I):
            if re.search(r"\b(?:not|never|no|isn't|wasn't)\s+$", content[:match.start()], re.I):
                continue
            if not re.match(r'\d|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday', match[1], re.I):
                return match[1].strip()
        return ''
    if profile.detail == 'who':
        for match in re.finditer(r'\bwith\s+(.+?)(?=\s+(?:on|at|next|tomorrow|today|but)\b|[.!?]|$)', content, re.I):
            if not re.search(r"\b(?:not|never|no|isn't|wasn't)\s+$", content[:match.start()], re.I):
                return match[1].strip()
        return ''
    return content.strip()


def natural(text):
    text = re.sub(r'^I\b', 'You', text.strip(), flags=re.I)
    text = re.sub(r'\bmy\b', 'your', text, flags=re.I)
    return text[0].upper() + text[1:] if text else text


def local_answer(profile, doc):
    content = doc['answer_content']
    if profile.facet:
        value = doc.get('starts_at') if profile.facet == 'session' else doc.get('reminder_at')
        label = 'work session' if profile.facet == 'session' else 'reminder'
        state = doc.get('status')
        if state in {'done', 'completed', 'cancelled', 'dismissed', 'skipped', 'paused'}:
            return f'The saved {label} is attached to a {state} record; it is not an active scheduled reminder or session.', 'inactive_record', ''
        if value:
            return f'The saved {label} is scheduled for {value}.', 'detail_found', value
        return f'I found a matching saved record, but no {label} was saved.', 'missing_detail', ''
    value = detail(profile, doc, content)
    kind = disposition(doc, content)
    activity = subject(profile)
    if activity and not tokens(activity).issubset(tokens(content)):
        activity = ''  # Do not promote an unmatched part of the question into a fact.
    if profile.planning and kind == 'past':
        return 'I found a past mention of that activity, but no saved future plan.', 'past_event', ''
    if profile.detail == 'when' and kind == 'negated':
        return 'I found a cancelled or ruled-out mention of that activity, not an active plan.', 'negated_event', ''
    if profile.detail == 'when':
        if activity:
            prefix = f'I found that you want to {activity}' if kind == 'wish' else f'I found your plan to {activity}'
            if not value:
                return prefix + ', but no date was saved.', 'missing_detail', ''
            when = value if re.match(r'^(?:today|tomorrow|yesterday|last |next |this )', value, re.I) else 'on ' + value
            if kind == 'past':
                verb, rest = activity.split(' ', 1)
                past = {'play':'played','meet':'met','call':'called','buy':'bought','visit':'visited',
                        'send':'sent','submit':'submitted','travel':'traveled','book':'booked','renew':'renewed'}[verb]
                return f'You {past} {rest} {when}.', 'detail_found', value
            if kind == 'wish':
                return f'You mentioned wanting to {activity} {when}; it was a wish, not a confirmed commitment.', 'detail_found', value
            qualifier = 'tentatively planned' if kind == 'tentative' else 'planned'
            return f'You {qualifier} to {activity} {when}.', 'detail_found', value
        if not value:
            return 'I found a matching saved record, but no date was saved.', 'missing_detail', ''
        return f'The saved date is {value}.', 'detail_found', value
    if profile.detail in {'where', 'who'}:
        if not value:
            missing = 'location' if profile.detail == 'where' else 'person'
            return f'I found a matching saved record, but no {missing} was saved.', 'missing_detail', ''
        return f'The saved {"location" if profile.detail == "where" else "person"} is {value}.', 'detail_found', value
    # For a general recall query, quote only the one matching clean sentence.
    text = natural(content)
    if len(text) > 280:
        text = text[:277].rsplit(' ', 1)[0] + '…'
    return text.rstrip('.!?') + '.', 'detail_found', content


def valid_response(profile, doc, candidate, required=''):
    """Conservative deterministic guard; invalid prose uses the safe local answer."""
    if not candidate or len(candidate) > 320 or '\n' in candidate or INTERNAL.search(candidate):
        return False
    if len(re.findall(r'[.!?](?:\s|$)', candidate)) > 1:
        return False
    if required and required.casefold() not in candidate.casefold():
        return False
    if profile.detail == 'when' and required:
        expected_dates = {m[0].casefold() for m in DATE.finditer(required)}
        if {m[0].casefold() for m in DATE.finditer(candidate)} != expected_dates:
            return False
    if re.search(r'\b(?:i|we) (?:have )?(?:sent|scheduled|deleted|created|completed|booked)\b', candidate, re.I):
        return False
    negation = r"\b(?:not|never|unpaid|cannot|can't|won't|isn't|wasn't)\b"
    if bool(re.search(negation, candidate, re.I)) != bool(re.search(negation, doc['answer_content'], re.I)):
        return False
    if disposition(doc, doc['answer_content']) != 'plan' and re.search(r'\b(?:confirmed|committed|you (?:have )?plan(?:ned)?|you (?:are )?planning|you will)\b', candidate, re.I):
        return False
    if disposition(doc, doc['answer_content']) != 'past' and re.search(r'\byou (?:played|finished|completed|bought|visited|sent|met)\b', candidate, re.I):
        return False
    allowed = tokens(doc['answer_content'] + ' ' + (required or ''))
    # A supported answer can rephrase pronouns/tense, not add new factual terms.
    return not (tokens(candidate) - allowed - {'saved', 'date', 'person', 'location'})
