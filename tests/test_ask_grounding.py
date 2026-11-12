"""ASK must answer personal questions from the Library only, and say so when there is nothing.

Regression suite built from the failure types seen with a real project ("ChaiOS" is a made-up name here):
definition, decision and reason, feedback, blocker, responsibilities, names, commitments and attention.
The model is mocked: these tests check what the code lets through, not how clever a model is.
"""
import importlib
import json
import re
import sys
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

_MODULES = ("app.main", "app.database", "app.auth", "app.config", "app.assistant", "app.retrieval.ask")

INSUFFICIENT = "I do not have enough matching information in your inbox to answer that."

NOTES = {
    "definition": "ChaiOS is our internal operating system for the tea cafe franchise. It handles orders, inventory and staff rosters.",
    "decision": "Decision: we will build ChaiOS on SQLite first because setup is simple and the team already knows it. Postgres can wait until we have ten outlets.",
    "feedback": "Feedback from Meera on the ChaiOS prototype: the order screen is too crowded, and she wants a bigger Pay button.",
    "blocker": "The ChaiOS prototype is blocked because the printer integration is incomplete. Waiting for Ankit to send the printer SDK.",
    "owners": "Responsibilities for ChaiOS: Nisha owns the inventory module, Dev owns the order screen, and I own the staff roster.",
    "promise": "I promised Rahul I would send the ChaiOS pilot plan by Friday.",
    "noise": "Buy milk and bread on the way home.",
}
PEOPLE_IN_NOTES = {"Meera", "Ankit", "Nisha", "Dev", "Rahul"}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'grounding.db'}")
    monkeypatch.setenv("LIFE_INBOX_AUTO_CREATE_TABLES", "1")
    monkeypatch.setenv("LIFE_INBOX_UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    for name in _MODULES:
        sys.modules.pop(name, None)
    main = importlib.import_module("app.main")
    database = importlib.import_module("app.database")
    with TestClient(main.app) as test_client:
        yield test_client
    database.engine.dispose()
    for name in _MODULES:
        sys.modules.pop(name, None)


@pytest.fixture()
def library(client):
    ids = {}
    for key, text in NOTES.items():
        ids[key] = client.post("/api/items?save_anyway=true", json={"raw_text": text}).json()["id"]
    return ids


def ask(client, question, history=None):
    response = client.post("/api/ask", json={"question": question, "history": history or []})
    assert response.status_code == 200, response.text
    return response.json()


def say(client, message, history=None):
    response = client.post("/api/assistant", json={"message": message, "history": history or []})
    assert response.status_code == 200, response.text
    return response.json()


def mock_model(monkeypatch, answer, confidence="high", seen=None):
    """A model that answers with `answer`, citing the first evidence passage it is shown."""
    import openai

    def create(**kwargs):
        prompt = kwargs["input"]
        if seen is not None:
            seen.append(prompt)
        ids = re.findall(r'"citation_id":\s*"([^"]+)"', prompt)[:1]
        return SimpleNamespace(output_text=json.dumps({"answer": answer, "confidence": confidence, "citation_ids": ids}))

    monkeypatch.setenv("OPENAI_API_KEY", "configured-for-test")
    monkeypatch.setattr(openai, "OpenAI", lambda: SimpleNamespace(responses=SimpleNamespace(create=create)))


def cited_ids(payload):
    return {c["item_id"] for c in payload.get("citations", [])}


def capitalised_words(text):
    return set(re.findall(r"\b[A-Z][a-z]{2,}\b", text))


# ---- finding the right note, and answering from it (no model) ------------------------------------------------

@pytest.mark.parametrize("question,note", [
    ("What is ChaiOS?", "definition"),
    ("Why did we choose SQLite for ChaiOS?", "decision"),
    ("What feedback did Meera give on the ChaiOS prototype?", "feedback"),
    ("What is blocking the ChaiOS prototype?", "blocker"),
    ("Who owns the order screen in ChaiOS?", "owners"),
    ("What did I promise Rahul?", "promise"),
])
def test_the_right_note_is_cited_and_its_words_are_in_the_answer(client, library, question, note):
    payload = ask(client, question)
    assert library[note] in cited_ids(payload), payload
    key_words = {"definition": "operating system", "decision": "setup is simple", "feedback": "too crowded",
                 "blocker": "printer", "owners": "order screen", "promise": "pilot plan"}[note]
    assert key_words in payload["answer"].lower(), payload["answer"]


def test_names_in_the_answer_all_come_from_the_notes(client, library):
    payload = ask(client, "Who is working on ChaiOS?")
    notes_text = " ".join(NOTES.values())
    app_words = {"Based", "Also", "Item", "Connected", "User", "Related"}  # words the app itself writes
    invented = {w for w in capitalised_words(payload["answer"]) if w not in notes_text and w not in app_words}
    assert not invented, invented


def test_nothing_in_the_library_says_so_clearly(client, library):
    payload = ask(client, "What did Priya say about the Mumbai launch?")
    assert payload["answer"] == INSUFFICIENT and payload["citations"] == []


# ---- the model may phrase, but every claim must be in the cited evidence --------------------------------------

def test_an_invented_answer_with_a_valid_citation_is_rejected(client, library, monkeypatch):
    mock_model(monkeypatch, "Rahul approved a budget of 5 lakh on 12 Nov, so nothing is blocking it.")
    payload = ask(client, "What is blocking the ChaiOS prototype?")
    text = payload["answer"].lower()
    assert "approved" not in text and "lakh" not in text and "12 nov" not in text
    assert payload["mode"] != "llm_grounded"
    assert "printer" in text or payload["answer"] == INSUFFICIENT


def test_only_the_unsupported_sentence_is_dropped(client, library, monkeypatch):
    mock_model(monkeypatch, "The order screen is too crowded. Priya will redesign it by Monday.")
    payload = ask(client, "What feedback did Meera give on the ChaiOS prototype?")
    assert "crowded" in payload["answer"]
    assert "Priya" not in payload["answer"] and "Monday" not in payload["answer"]
    assert payload["validation"]["removed"], payload.get("validation")


def test_a_faithful_paraphrase_is_kept(client, library, monkeypatch):
    mock_model(monkeypatch, "Meera said the order screen is too crowded and asked for a bigger Pay button.")
    payload = ask(client, "What feedback did Meera give on the ChaiOS prototype?")
    assert payload["mode"] == "llm_grounded"
    assert "bigger Pay button" in payload["answer"]
    assert payload["validation"]["removed"] == []


def test_a_wrong_person_for_a_real_fact_is_rejected(client, library, monkeypatch):
    mock_model(monkeypatch, "Ankit owns the order screen.")
    payload = ask(client, "Who owns the order screen in ChaiOS?")
    assert "Ankit owns" not in payload["answer"]
    assert payload["mode"] != "llm_grounded"


# ---- personal questions never go to ungrounded chat ----------------------------------------------------------

@pytest.mark.parametrize("message", [
    "What is ChaiOS?",
    "Who is Priya?",
    "Tell me about the ChaiOS prototype",
    "Why did we pick SQLite?",
])
def test_personal_questions_are_routed_to_ask(client, library, message):
    assert say(client, message)["intent"]["kind"] == "memory_question"


def test_a_personal_question_with_no_evidence_is_not_answered_from_general_knowledge(client, monkeypatch):
    seen = []
    mock_model(monkeypatch, "ChaiOS is a Linux distribution for tea lovers.", seen=seen)
    reply = say(client, "What is ChaiOS?")  # empty Library
    assert reply["intent"]["kind"] == "memory_question"
    assert "Linux" not in json.dumps(reply)
    assert not seen, "the model must not be asked to answer a personal question with no evidence"


def test_clear_general_questions_still_get_a_general_answer(client):
    assert say(client, "What is the capital of France?")["intent"]["kind"] == "general_knowledge"
    assert say(client, "Explain recursion in simple words")["intent"]["kind"] == "general_knowledge"


def test_a_library_match_beats_a_general_looking_question(client, library):
    # "explain ..." looks general, but the Library has a note about it, so ASK answers from the note
    assert say(client, "Explain the ChaiOS decision")["intent"]["kind"] == "memory_question"


def test_unrelated_notes_are_not_cited(client, library):
    payload = ask(client, "Who owns the order screen in ChaiOS?")
    assert library["noise"] not in cited_ids(payload)


@pytest.mark.xfail(strict=True, reason="Stage 3/4 (sentence-level evidence): today the answer dumps the whole note, not the one sentence")
def test_the_answer_is_the_one_sentence_that_answers(client, library):
    answer = ask(client, "Who owns the order screen in ChaiOS?")["answer"]
    assert "Dev owns the order screen" in answer and "Nisha" not in answer
