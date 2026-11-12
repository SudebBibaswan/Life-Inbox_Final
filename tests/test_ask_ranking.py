"""Ask must lead with the sentence that has the shape the question asks for, not any note that shares a name.

Before this, "What is ChaiOS?" led with the promise note, "What is stopping the prototype?" with the feedback
note, and "Who is responsible for what?" never cited the responsibilities note. No model is used here.
"""
import pytest

from tests.test_ask_grounding import NOTES, ask, cited_ids, client, library  # noqa: F401  (fixtures)
from app.retrieval.question_type import classify, names_in


@pytest.mark.parametrize("question,note", [
    ("What is ChaiOS?", "definition"),
    ("Why did we pick SQLite?", "decision"),
    ("What is stopping the prototype?", "blocker"),
    ("What is blocking ChaiOS?", "blocker"),
    ("Who is responsible for what in ChaiOS?", "owners"),
    ("Who owns the inventory module?", "owners"),
    ("What did I promise Rahul?", "promise"),
])
def test_the_first_cited_note_is_the_one_with_the_right_shape(client, library, question, note):
    payload = ask(client, question)
    assert payload["citations"], payload
    assert payload["citations"][0]["item_id"] == library[note], payload["citations"][0]
    # and the answer shows that note's own words
    assert NOTES[note].split(".")[0][:40] in payload["answer"], payload["answer"]


def test_a_definition_question_is_not_answered_with_a_note_that_only_mentions_the_name(client, library):
    payload = ask(client, "What is ChaiOS?")
    assert cited_ids(payload) == {library["definition"]}
    assert "pilot plan" not in payload["answer"]


def test_who_is_involved_lists_people_from_the_notes_and_nothing_else(client, library):
    payload = ask(client, "Which people are involved in ChaiOS?")
    listed = payload["answer"].split(":", 1)[1].strip(" .").split(", ")
    assert set(listed) == {"Rahul", "Meera", "Ankit", "Nisha", "Dev"}
    for word in ("Pay", "SQLite", "Postgres", "ChaiOS", "Friday"):
        assert word not in listed
    assert payload["citations"] and cited_ids(payload) <= set(library.values())


def test_citations_use_the_start_of_the_note_not_an_item_number(client, library):
    payload = ask(client, "What is ChaiOS?")
    assert not payload["citations"][0]["title"].startswith("Item ")
    assert payload["citations"][0]["title"].startswith("ChaiOS is our internal")


def test_a_question_with_no_recognisable_shape_is_ranked_as_before(client, library):
    payload = ask(client, "ChaiOS pilot plan Friday")
    assert payload["citations"][0]["item_id"] == library["promise"]


def test_asking_about_something_that_is_not_in_the_library_still_says_so(client, library):
    for question in ("What is Kestrel?", "What is blocking Project Falcon?", "Who owns the Zeppelin module?"):
        assert ask(client, question)["confidence"] == "insufficient", question


@pytest.mark.parametrize("question,shape,term", [
    ("What is ChaiOS?", "definition", "ChaiOS"),
    ("What is blocking the ChaiOS prototype?", "blocker", "ChaiOS"),   # blocker wins over definition
    ("What is due before 20 Nov?", "definition", None),                 # a month is not a project
    ("explain the thing we are building", "definition", None),
    ("Why did we pick SQLite?", "decision", "SQLite"),
    ("Which people are involved in ChaiOS?", "people", "ChaiOS"),
])
def test_question_shape_and_subject(question, shape, term):
    assert classify(question) == (shape, term)


def test_names_come_only_from_person_positions():
    assert names_in("Feedback from Meera on the ChaiOS prototype: too crowded, wants a bigger Pay button.") == ["Meera"]
    assert names_in("Responsibilities for ChaiOS: Nisha owns inventory, Dev owns the order screen.") == ["Nisha", "Dev"]
    assert names_in("Decision: build ChaiOS on SQLite first. Postgres can wait.") == []
