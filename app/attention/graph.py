"""A personal knowledge graph built from the person's own notes and tasks (T14).

Nothing is stored: the graph is worked out on request from the owner's items and tasks, so
it can never outlive a deleted note or show someone else's data. Every link names the notes
it came from.

Nodes: people, places, notes, tasks. Links:
  * mentions     note  -> person/place
  * made_from    task  -> note
  * waiting_on   note  -> person   (the note says it is waiting on them)
  * with         person -> place    (named together in the same note)
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Optional

from app.attention.headsup import WAITING, _text as headsup_text

# Not at the start of the text, a line, or a sentence.
_MID_PHRASE = re.compile(r"(?<![.!?:\n•\-]\s)(?<![.!?:\n•\-])(?<!^)\b([A-Z][a-z]{2,}(?:\s+[A-Z][a-z]{2,})*)\b")
_MONTHS = {"Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"}
_PHRASE = re.compile(r"\b([A-Z][a-z]{2,}(?:\s+[A-Z][a-z]{2,})*)\b")
# "recommended Atomic Habits", "watch Sholay": a capitalised name after these words is a book,
# film or thing, not a person.
_THING_AFTER = re.compile(
    r"\b(?:recommended|recommends|read|reading|watch|watched|watching|book|books|bought|ordered|order|"
    r"listen to|listened to|movie|film|show|series|app)\s+([A-Z][a-z]{2,}(?:\s+[A-Z][a-z]{2,})*)\b"
)
# "the Jaipur trip", "our Goa holiday": the name before a trip word is a place.
_PLACE_TRIP = re.compile(r"\b(?:the|a|our|my|this|that)\s+([A-Z][a-z]{2,}(?:\s+[A-Z][a-z]{2,})*)\s+(?:trip|visit|holiday|vacation|tour|getaway)\b")
_PLACE_BEFORE = re.compile(r"\b(?:in|to|at|from|near|visit|visiting|around)\s+([A-Z][a-z]{2,}(?:\s+[A-Z][a-z]{2,})*)\b")
_NOT_ENTITIES = {
    "The", "This", "That", "These", "Those", "Need", "Waiting", "Still", "Remember", "Remind", "Note", "Plan",
    "Book", "Buy", "Call", "Check", "Pay", "Renew", "Send", "Ask", "Order", "Try", "Planning", "Meeting",
    "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday", "Today", "Tomorrow",
    "January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
    "November", "December", "Also", "And", "But", "For", "With", "Dates", "Hotel", "Train", "Trip",
    "Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun", "Pillow", "Screenshots", "Tesseract", "Image", "Photo",
}


def _text(item: dict) -> str:
    return headsup_text(item)


def _first_line(item: dict) -> str:
    text = re.sub(r"\s+", " ", _text(item)).strip()
    return text[:70] + ("…" if len(text) > 70 else "")


def build_graph(items: list[dict], tasks: list[dict], *, focus: Optional[str] = None) -> dict:
    nodes: dict[str, dict] = {}
    edges: dict[tuple, dict] = {}

    def node(node_id: str, kind: str, label: str, **extra) -> str:
        nodes.setdefault(node_id, {"id": node_id, "kind": kind, "label": label, **extra})
        return node_id

    def edge(a: str, b: str, kind: str, item_id: int) -> None:
        row = edges.setdefault((a, b, kind), {"from": a, "to": b, "type": kind, "source_item_ids": []})
        if item_id not in row["source_item_ids"]:
            row["source_item_ids"].append(item_id)

    # A capitalised word counts as a name only mid-sentence, and only if the person never
    # writes it in lower case anywhere ("Renewal" at a line start is not a person).
    # Names can run over several words ("Hawa Mahal").
    lower_words = {w for item in items for w in re.findall(r"\b[a-z]{3,}\b", _text(item))}

    def is_name(phrase: str) -> bool:
        return all(
            w not in _NOT_ENTITIES and w.lower() not in lower_words and w[:3] not in _MONTHS
            for w in phrase.split()
        )

    # Seen as a name mid-sentence anywhere means a name at a line start too ("Rahul: dates ...").
    known = {m.group(1) for item in items for m in _MID_PHRASE.finditer(_text(item)) if is_name(m.group(1))}
    # Once something is a place ("in Jaipur"), it is a place in every note, and never a person.
    places = {
        p
        for item in items
        for p in _PLACE_BEFORE.findall(_text(item)) + _PLACE_TRIP.findall(_text(item))
        if is_name(p)
    }

    things = {t for item in items for t in _THING_AFTER.findall(_text(item))} - places

    for item in items:
        text = _text(item)
        found = list(dict.fromkeys(p for p in _PHRASE.findall(text) if (p in known or p in places) and p not in things))
        if not found:
            continue
        note_id = node(f"note:{item['id']}", "note", _first_line(item), item_id=item["id"],
                       outdated=bool(item.get("outdated")), date=(item.get("created_at") or "")[:10])
        people = [p for p in found if p not in places]
        for place in (p for p in found if p in places):
            plid = node(f"place:{place.lower()}", "place", place)
            edge(note_id, plid, "mentions", item["id"])
            for person in people:
                edge(f"person:{person.lower()}", plid, "with", item["id"])
        for person in people:
            pid = node(f"person:{person.lower()}", "person", person)
            edge(note_id, pid, "mentions", item["id"])
            if WAITING.search(text):
                edge(note_id, pid, "waiting_on", item["id"])

    for task in tasks:
        sources = [f"note:{i}" for i in task.get("source_item_ids") or [] if f"note:{i}" in nodes]
        if not sources:
            continue
        tid = node(f"task:{task['id']}", "task", task["text"], task_id=task["id"], status=task["status"])
        for source in sources:
            edge(tid, source, "made_from", int(source.split(":")[1]))

    graph = {"nodes": list(nodes.values()), "edges": list(edges.values())}
    return _focus(graph, focus) if focus else {**graph, "focus": None, "blockers": []}


def _focus(graph: dict, focus: str) -> dict:
    """Keep what is within two links of the focus word, and say what is blocking it."""
    want = focus.strip().lower()
    starts = {n["id"] for n in graph["nodes"] if want and want in n["label"].lower()}
    if not starts:
        return {"nodes": [], "edges": [], "focus": focus, "blockers": []}
    neighbours = defaultdict(set)
    for e in graph["edges"]:
        neighbours[e["from"]].add(e["to"])
        neighbours[e["to"]].add(e["from"])
    keep = set(starts)
    frontier = set(starts)
    for _ in range(2):
        frontier = {m for n in frontier for m in neighbours[n]} - keep
        keep |= frontier
    nodes = [n for n in graph["nodes"] if n["id"] in keep]
    edges = [e for e in graph["edges"] if e["from"] in keep and e["to"] in keep]
    by_id = {n["id"]: n for n in nodes}
    blockers = []
    for e in edges:
        if e["type"] == "waiting_on" and not by_id[e["from"]].get("outdated"):
            blockers.append({"waiting_on": by_id[e["to"]]["label"], "note": by_id[e["from"]]["label"],
                             "source_item_ids": e["source_item_ids"]})
    for n in nodes:
        if n["kind"] == "task" and n.get("status") == "open" and blockers:
            blockers.append({"open_task": n["label"], "task_id": n["task_id"],
                             "source_item_ids": [e["to"] for e in edges if e["from"] == n["id"]]})
    return {"nodes": nodes, "edges": edges, "focus": focus, "blockers": blockers}
