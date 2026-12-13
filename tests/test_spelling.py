"""Autocorrect (app/static/spelling.js) on the real word list: clear typos are fixed; real words, names,
Hinglish and words of today are left alone; when two words fit equally, nothing changes."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from app.writing import FIXES, KEEP

STATIC = Path(__file__).resolve().parents[1] / "app" / "static"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is required for JS helper tests")


def correct(cases: list, mine: dict | None = None, next_words: dict | None = None) -> list:
    script = f"""
const S = require('./spelling.js');
const dict = S.parseWordList(require('fs').readFileSync('words-en.txt', 'utf8'));
const mine = new Map(Object.entries({json.dumps(mine or {})}));
const sp = S.createSpeller({{dict, mine, next: {json.dumps(next_words or {})}, fixes: {json.dumps(FIXES)}, keep: {json.dumps(KEEP)}}});
console.log(JSON.stringify({json.dumps(cases)}.map(([w, o]) => sp.correct(w, o || {{}}))));
"""
    done = subprocess.run([NODE, "-e", script], check=True, capture_output=True, text=True, cwd=str(STATIC))
    return json.loads(done.stdout)


def test_clear_typos_are_fixed():
    typos = {"meetting": "meeting", "remeber": "remember", "tomorow": "tomorrow", "becuse": "because",
             "seperate": "separate", "appointmnet": "appointment", "whta": "what", "frmo": "from",
             "problme": "problem", "definately": "definitely", "accomodation": "accommodation",
             "neccesary": "necessary", "knwo": "know", "insurace": "insurance", "grocries": "groceries", "teh": "the"}
    assert correct([[w, None] for w in typos]) == list(typos.values())


def test_real_words_names_and_hinglish_stay():
    words = ["colour", "color", "groceries", "okay", "kuch", "yaar", "theek", "nahi", "karo", "wifi", "googled",
             "zamindari", "gonna", "dentists"]
    assert correct([[w, None] for w in words]) == [None] * len(words)
    # a capital in the middle of a sentence is most likely a name
    assert correct([["Thier", {"sentenceStart": False}], ["Becuse", {"sentenceStart": True}]]) == ["Their", "Because"]
    assert correct([["Rohna", {"sentenceStart": False}]]) == [None]


def test_their_own_words_win_and_case_is_kept():
    mine = {"rohan": {"form": "Rohan", "n": 3}}
    assert correct([["rohna", None], ["MEETTING", None]], mine=mine) == ["Rohan", None]
    assert correct([["Meetting", {"sentenceStart": True}]]) == ["Meeting"]


def test_harder_typos_far_keys_stray_keys_and_joined_words():
    # two slips with a far key ("tomoorwo"), keys hit by accident at the end, and two words with no space
    assert correct([["tomoorwo", {"sentenceStart": True}], ["dinnersfss", None], ["badmintonn", None],
                    ["notesapp", None], ["apointmnet", None]]) == ["tomorrow", "dinners", "badminton", "notes app", "appointment"]
    # a tail that could be a real word is never thrown away, and long unknown words are left alone
    assert correct([["meetingtomorrow", None], ["screenshotting", None], ["zamindari", None]]) == [None, None, None]


def test_a_misspelling_in_your_own_notes_does_not_block_the_fix():
    mine = {"tommorow": {"form": "tommorow", "n": 3}, "tomorrow": {"form": "tomorrow", "n": 2}}
    assert correct([["tomoorwo", None], ["tommorow", None]], mine=mine) == ["tomorrow", "tomorrow"]
