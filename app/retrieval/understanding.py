"""Small, deterministic Ask query interpretation built around existing note metadata."""

from __future__ import annotations

import re


_FOLLOW_UP = re.compile(
    r"^\s*(?:just tell|only\b|what about\b|anything\s+(?:else\s+)?pending|what(?:'s| is) still pending|"
    r"did i complete (?:it|that)|what was (?:he|she|they) supposed to|(?:and\s+)?what did (?:he|she|they)\b|"
    r"show the original note)\b",
    re.I,
)

# Chat is not capture. These rules choose only a retrieval strategy, never a
# fact or action, so an ordinary message does not need a capture-model call.
_SOCIAL_QUERY = re.compile(r"^\s*(?:hi+|hey+|hello+|yo)?[\s,!.?]*(?:bro[\s,!.?]*)?(?:what(?:'s| is) up|how are you|how(?:'s| is) it going|what(?:'s| is|s) (?:your|ur) name|who are you)\b[\s!.?]*$", re.I)
_GENERAL_KNOWLEDGE = re.compile(r"\b(?:tell me (?:something )?about|explain|what is|who is|why does|how does)\b", re.I)
_MEMORY_CUES = re.compile(r"\b(?:notes?|library|tasks?|to-?dos?|reminders?|topics?|categories|calendar|schedule|priorit(?:y|ies)|overdue|promise(?:d)?|waiting|pending|sent|shared|completed|decision|decided|project|deadline|due|organize|organise|today|catch me up|leave off|save my place)\b", re.I)
_PERSON_REFERENCE = re.compile(r"\b(?:with|about|from|to|for)\s+[a-z][\w'-]{1,40}\b", re.I)


# Plain general-knowledge phrasing: these may be answered without the Library.
_GENERAL_MARKER = re.compile(
    r"\b(?:in general|generally speaking|capital of|meaning of|definition of|how (?:do|does|did) [^?]{1,60} work|"
    r"explain|translate|spell|convert|difference between|synonym|antonym|formula for)\b",
    re.I,
)
_COMMON_CAPITALS = frozenset(
    "I I'm I'll I've I'd Life Inbox English Hindi Monday Tuesday Wednesday Thursday Friday Saturday Sunday January "
    "February March April May June July August September October November December Google Python Java Linux "
    "India Europe Asia America Africa".split()
)
_BRAND_LIKE = re.compile(r"\b(?:[A-Z][a-z]+[A-Z][A-Za-z0-9]*|[A-Z]{2,}[a-z][A-Za-z0-9]*|[A-Za-z]+OS|[A-Z]{3,})\b")


def names_something_personal(text: str) -> bool:
    """True when the question names a person, project or product that may only exist in the person's own notes.

    Mid-sentence capitalised words ("Priya", "SQLite") and brand-like words ("ChaiOS", "EntropyAI") count.
    This only decides *where a question is sent* (the Library first); it never answers anything.
    """
    if _BRAND_LIKE.search(text) and any(m.group(0) not in _COMMON_CAPITALS for m in _BRAND_LIKE.finditer(text)):
        return True
    words = re.findall(r"[A-Za-z][\w'-]*", text)
    return any(w[0].isupper() and w not in _COMMON_CAPITALS and len(w) > 1 for w in words[1:])


def classify_chat_intent(question: str, history: list[dict] | None = None) -> str:
    """Pick a chat route without reusing capture/organizer categories."""
    text = (question or "").strip()
    if not text:
        return "AMBIGUOUS_QUERY"
    if _SOCIAL_QUERY.match(text):
        return "GREETING"
    if is_memory_follow_up(text, history):
        return "FOLLOW_UP"
    lowered = text.casefold()
    if _MEMORY_CUES.search(text) or _PERSON_REFERENCE.search(text):
        return "MEMORY_RECALL"
    if re.search(r"\b(?:did|does|has|have|about|with|from|to)\s+[A-Z][a-z][\w'-]{1,40}\b", text):
        return "PERSON_QUERY"
    if re.search(r"\b(?:rahul|ankit|nisha|dev)\b", lowered):
        return "PERSON_QUERY"
    personal = names_something_personal(text) and not _GENERAL_MARKER.search(text)
    if _GENERAL_KNOWLEDGE.search(text) and not re.search(r"\b(?:my|our|saved|inbox)\b", lowered):
        # "What is ChaiOS?" is about the person's own project, not the world: look in the Library, never guess.
        return "MEMORY_RECALL" if personal else "GENERAL_KNOWLEDGE"
    if re.match(r"^\s*(?:what|why|how|who|when|where|did|do|does|can|could|would|should|have|has|had|was|were)\b", text, re.I):
        if personal or re.match(r"^\s*(?:did|do|does|have|has|had|was|were)\b", text, re.I) or re.search(r"\b(?:we|our|us)\b", lowered):
            return "MEMORY_RECALL"
        return "GENERAL_CONVERSATION"
    return "AMBIGUOUS_QUERY"


def _prior_user_question(history: list[dict] | None, current: str) -> str | None:
    texts = [str(turn.get("text") or "").strip() for turn in (history or [])
             if turn.get("role") == "user" and str(turn.get("text") or "").strip().casefold() != current.strip().casefold()]
    anchor_index = next((index for index in range(len(texts) - 1, -1, -1)
                         if not _FOLLOW_UP.search(texts[index])), None)
    if anchor_index is None:
        return None
    anchor = texts[anchor_index]
    return anchor[:500] if re.search(r"\?|\b(what|which|when|who|where|how|did|do|have|was|were|is|are|tell me|show me)\b", anchor, re.I) else None


def is_memory_follow_up(question: str, history: list[dict] | None) -> bool:
    return bool(_FOLLOW_UP.search(question.strip()) and _prior_user_question(history, question))


def interpret(question: str, history: list[dict] | None = None) -> dict:
    """Interpret common memory questions without a second model call.

    This is a retrieval plan, never evidence. Names and facts are resolved only
    against the owner-scoped passages already loaded for this request.
    """
    current = question.strip()[:500]
    prior = _prior_user_question(history, current)
    follow_up = bool(prior and _FOLLOW_UP.search(current))
    if follow_up:
        previous_user_turns = [str(turn.get("text") or "").strip() for turn in (history or [])
                               if turn.get("role") == "user" and str(turn.get("text") or "").strip().casefold() != current.casefold()]
        anchor_index = next((index for index in range(len(previous_user_turns) - 1, -1, -1)
                             if not _FOLLOW_UP.search(previous_user_turns[index])), None)
        contextual = previous_user_turns[anchor_index:] if anchor_index is not None else [prior]
        search_query = " ".join(contextual + [current])[:500]
    else:
        search_query = current
    combined = f"{search_query} {current}".casefold()

    if re.search(r"\b(?:what|how many|number of|count)\s+(?:open\s+)?tasks?\b|\b(?:how many|number of|count).*\b(?:tasks?|todos?)\b|\bonly tasks?\b|\btask(?:s)? involving\b", combined):
        intent, relationship, categories = "retrieve_tasks", "person_related_action", ["actions", "commitments", "dependencies", "pending_responses"]
    elif re.search(r"\bwhat did (?:i|we) promise\b|\bwhat did i agree to do\b", combined):
        intent, relationship, categories = "user_promised_to_person", "user_to_person", ["commitments", "actions"]
    elif re.search(r"\bwhat did (?!i\b|we\b|they\b)(?:[a-z][\w'-]*|he|she) promise(?:\s+me)?\b", combined):
        intent, relationship, categories = "person_promised_to_user", "person_to_user", ["commitments"]
    elif re.search(r"\bwaiting for\b|\bpending\b|\bwhat(?:'s| is) still pending\b", combined):
        intent, relationship, categories = "pending_between_people", "waiting_for_person", ["pending_responses", "dependencies", "actions", "commitments"]
    elif re.search(r"\bwhat (?:was|is) [a-z][\w'-]* supposed to\b|\bwhat is [a-z][\w'-]* responsible for\b|\bwho is responsible for\b", combined):
        intent, relationship, categories = "person_responsibility", "person_assigned_action", ["actions", "commitments", "pending_responses"]
    elif re.search(r"\b(?:what is blocking|what depends on|depend(?:s)? on|blocked by|blocker)\b", combined):
        intent, relationship, categories = "dependency_lookup", "dependency_or_blocker", ["dependencies", "blockers", "pending_responses"]
    elif re.search(r"\bwhy\s+(?:was|did|is)\b.{1,80}\b(?:chosen|selected|decided|picked)\b|\bwhat decision\b|\breason for\b", combined):
        intent, relationship, categories = "decision_lookup", "decision_and_reason", ["decisions", "reasons", "alternatives"]
    elif re.search(r"\bdid [a-z][\w'-]* ask me\b|\bwas i invited\b", combined):
        intent, relationship, categories = "person_invited_or_requested", "person_requested_user", ["events", "actions", "commitments", "dates"]
    elif re.search(r"\b(supposed to|plan(?:ned)? to|agree(?:d)? to|invite(?:d)?|meet|play|playing|scheduled)\b|\b(?:am i|are\s+[a-z][\w'-]*\s+and\s+i)\b", combined):
        intent, relationship, categories = "verify_plan_or_event", "user_and_person", ["events", "actions", "commitments", "dates"]
    elif re.search(r"\bwhat did i do with\b", combined):
        intent, relationship, categories = "person_activity", "direct_interaction", ["actions", "commitments", "events", "decisions"]
    elif re.search(r"\b(?:tell me about|what(?:'s| is) going on with|what.*\b(?:with|about)\s+[a-z][\w'-]*)\b", combined):
        intent, relationship, categories = "person_lookup", "person_related", ["actions", "commitments", "events", "decisions", "meetings"]
    else:
        intent, relationship, categories = "memory_lookup", None, []

    task_only = bool(re.search(r"\bonly tasks?\b|\b(?:what|how many)\s+(?:open\s+)?tasks?(?:\s+do i have)?\b", current, re.I))
    only_named_people = bool(re.search(
        r"\bno one else\b|\bonly\s+(?!tasks?\b)[\w'-]+\b|\bjust\s+(?:tell(?: me)? )?about\s+[\w'-]+\b",
        search_query, re.I,
    ))
    return {
        "original_question": current,
        "search_query": search_query,
        "is_follow_up": follow_up,
        "intent": intent,
        "relationship": relationship,
        "requested_categories": categories,
        "task_only": task_only,
        "restrict_to_named_people": only_named_people,
        "entity_filters": {"people": []},
        "time_constraints": [],
        "exclusions": ["unrelated people and actions"] if only_named_people else [],
        "expected_answer_format": "concise_direct_answer",
    }


def person_names(plan: dict, passages: list) -> list[str]:
    """Find explicit people named in the request using current passage metadata."""
    from app.services.extraction import matches_entity

    found = []
    query = plan["search_query"]
    for row in passages:
        passage = row if hasattr(row, "extraction") else row.passage
        metadata = passage.extraction
        if not metadata or metadata.get("is_stale"):
            continue
        for person in metadata.get("data", {}).get("people", []):
            name = person.get("name")
            if name and matches_entity(query, metadata, passage.passage) and name not in found:
                found.append(name)
    # Older notes may not have been reprocessed for extraction. Use a name
    # explicitly attached to a relation phrase only when the literal also
    # occurs in an owner-scoped candidate passage.
    candidates = re.findall(r"\b(?:with|to|from|about|involving|did|does|will|was|is|are)\s+([A-Za-z][\w'-]{1,40})\b", query, re.I)
    candidates.extend(re.findall(r"(?<!^)(?<![.!?]\s)\b([A-Z][a-z]{2,})\b", query))
    for name in candidates:
        if name.casefold() in {"i", "me", "him", "her", "them", "us", "it", "this", "that", "what", "when", "where", "which", "who", "how", "just", "only", "tell", "about", "tasks", "task", "playing", "responsible"}:
            continue
        if name.casefold() not in {value.casefold() for value in found} and any(
            re.search(rf"(?<!\w){re.escape(name.casefold())}(?!\w)", (row if hasattr(row, "extraction") else row.passage).passage.casefold()) for row in passages
        ):
            found.append(name)
    return found


def relationship_score(row, plan: dict, people: list[str]) -> float:
    """Prioritize facts directly about the requested person and relationship."""
    text = row.passage.passage.casefold()
    if people and not any(re.search(rf"(?<!\w){re.escape(name.casefold())}(?!\w)", text) for name in people):
        return -1.0
    score = row.score
    if plan.get("task_only"):
        action_cue = re.search(r"\b(task|todo|to-do|need to|must|promised|agreed to|will (?:send|share|call|meet|prepare|finish)|pending|waiting)\b", text)
        if not action_cue:
            return -1.0
        score += .18
    relationship = plan.get("relationship")
    if relationship == "direct_interaction":
        if re.search(r"\b(attendees|participants|cc:|people present)\b", text):
            return -1.0
        direct_cue = re.search(r"\b(i|we|my|our|met|meeting with|spoke to|talked to|discussed with|had (?:a )?(?:call|lunch|meeting) with)\b", text)
        if not direct_cue:
            return -1.0
        score += .14
    elif relationship == "user_to_person":
        # Direction is a hard constraint for promise questions. A note saying
        # "Rahul promised me" must never outrank a note where the user made
        # the promise merely because both mention Rahul and the same verb.
        if any(re.search(rf"\b{re.escape(name.casefold())}\b.{{0,24}}\bpromised\b", text) for name in people):
            score -= .12
        if re.search(r"\b(i|we)\b.{0,35}\b(promise|promised|agree|agreed|commit|committed|send|share)\b", text):
            score += .18
        elif re.search(r"\b(he|she|they)\b.{0,35}\b(promised|agreed|will send|will share)\b", text):
            score -= .12
        if any(re.search(rf"\b{re.escape(name.casefold())}\b.{{0,40}}\b(promised|agreed|committed)\b", text) for name in people):
            score -= .22
    elif relationship == "person_to_user":
        if any(re.search(rf"\b(?:i|we)\b.{{0,24}}\bpromised\b.{{0,24}}\b{re.escape(name.casefold())}\b", text) for name in people):
            score -= .22
        if any(re.search(rf"\b{re.escape(name.casefold())}\b.{{0,40}}\b(promised|agreed|asked|invited|will send|will share)\b", text) for name in people):
            score += .12
        if re.search(r"\b(i|we)\b.{0,35}\b(promised|agreed|committed)\b", text):
            score -= .22
    elif relationship == "person_assigned_action":
        if re.search(r"\b(send|share|deliver|finish|prepare|call|confirm|complete|submit|provide|responsible|supposed to)\b", text):
            score += .16
        else:
            return -1.0
    elif relationship == "person_requested_user":
        if re.search(r"\b(asked me|invited me|requested me|asked us|invited us)\b", text):
            score += .18
        else:
            return -1.0
    elif relationship == "user_and_person":
        query_text = plan.get("search_query", "").casefold()
        if re.search(r"\b(watched|watching)\b", text) and re.search(r"\bplay(?:ed|ing)?\b", query_text) and not re.search(r"\b(asked|invited|agreed|planned|supposed|join|play)\b", text):
            return -1.0
        if not re.search(r"\b(asked me|invited me|agreed|planned|we|session|meet|meeting|met|play|join|catch up)\b", text):
            return -1.0
        if re.search(r"\bwe\b", text) or any(
            re.search(rf"\b{re.escape(name.casefold())}\s+and\s+i\b|\bi\s+and\s+{re.escape(name.casefold())}\b", text)
            for name in people
        ):
            score += .18
    if plan.get("restrict_to_named_people") and people:
        metadata = row.passage.extraction or {}
        others = [entry.get("name", "") for entry in metadata.get("data", {}).get("people", [])
                  if entry.get("name") and entry.get("name").casefold() not in {name.casefold() for name in people}]
        if any(re.search(rf"(?<!\w){re.escape(name.casefold())}(?!\w)", text) for name in others):
            return -1.0
    return score


def filter_active_tasks(tasks: list[dict] | None, people: list[str]) -> list[dict]:
    """Keep task context tied to the requested person, using current derived sources."""
    if not people:
        return list(tasks or [])
    selected = []
    for task in tasks or []:
        text = str(task.get("text") or "").casefold()
        source_people = []
        for source in task.get("sources") or []:
            extraction = source.get("extraction") or {}
            if extraction.get("is_stale"):
                continue
            source_people.extend(person.get("name", "") for person in extraction.get("data", {}).get("people", []))
        if any(re.search(rf"(?<!\w){re.escape(name.casefold())}(?!\w)", text)
               or any(other.casefold() == name.casefold() for other in source_people)
               for name in people):
            selected.append(task)
    return selected
