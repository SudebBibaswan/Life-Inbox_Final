"""The inbox analysis screen: what is in your inbox and what to do about it, from what you saved.

  * headline:  one sentence on what matters most right now,
  * counts:    notes, topics, open / overdue / due-today tasks,
  * focus:     the few open tasks to do first (overdue, today, tomorrow, then high priority),
  * similar:   the same thing written in two notes, what they share, and what to do ("Keep one"),
  * waiting:   someone you are waiting on,
  * topics:    how the notes spread over topics,
  * cleanup:   notes with no text yet, or that look like tests,
  * safety:    notes with text that reads like an instruction (treated as plain text, never obeyed).
"""

from __future__ import annotations

import re
from datetime import date
from typing import Optional

from app.safety import looks_like_injection

FOCUS_MAX = 5
SIMILAR_MAX = 4
_RANK = {"High": 0, "Medium": 1, "Low": 2}
_TESTISH = re.compile(r"\b(test|testing|asdf|lorem ipsum|dummy)\b", re.I)

# Words that say little about what a note is about, so they never make two notes "the same"
_STOP = set("""a an the and or but to for of in on at by with about from this that these those it its is are was be been
i me my we our you your he she they them his her their need needs should must will can could would want wanna get got go
going do does did make take have has had just also then there here into before after over under again more most very really
some any all one two three few lot lots yes not no when what which who how why if so than too up out off way like""".split())
_GENERIC = set("""plan plans planning trip trips call calls book booking check send buy order today tomorrow yesterday week
weekend month day days time note notes thing things later soon next last good new idea ideas met remember recommended
compare look try read watch finish prepare pick ask see find start keep work
jan january feb february mar march apr april may jun june jul july aug august sep sept september oct october nov november
dec december mon monday tue tuesday wed wednesday thu thursday fri friday sat saturday sun sunday""".split())
_WORD = re.compile(r"[A-Za-z][A-Za-z']+")


def _keys(text: str) -> list[str]:
    return [w.lower() for w in _WORD.findall(text) if len(w) >= 3 and w.lower() not in _STOP and w.lower() not in _GENERIC]


def _names(text: str) -> set[str]:
    """Capitalised words that are not just the start of a sentence (Papa, Rohan, Atomic, Habits)."""
    out = set()
    for m in _WORD.finditer(text):
        w = m.group(0)
        before = text[: m.start()].rstrip()
        starts_sentence = not before or before[-1] in ".!?:\n"
        if w[0].isupper() and not starts_sentence and w.lower() not in _STOP and w.lower() not in _GENERIC:
            out.add(w.lower())
    return out


def _subject(a: str, b: str, shared: set[str], names: set[str]) -> str:
    """What the two notes share, as short phrases taken from the first note ("Papa, property tax")."""
    words = _WORD.findall(a)
    lower_b = " ".join(w.lower() for w in _WORD.findall(b))
    phrases, used = [], set()
    i = 0
    while i < len(words):
        w = words[i]
        if w.lower() in shared and w.lower() not in used:
            j = i
            while j + 1 < len(words) and words[j + 1].lower() in shared and " ".join(x.lower() for x in words[i:j + 2]) in lower_b:
                j += 1
            phrases.append(" ".join(x if x.lower() in names else x.lower() for x in words[i:j + 1]))
            used.update(x.lower() for x in words[i:j + 1])
            i = j + 1
        else:
            i += 1
    phrases.sort(key=lambda p: -len(p.split()))
    picked: list[str] = []
    for phrase in phrases:  # "insurance renewal", not "insurance renewal, car insurance"
        if not any(set(phrase.lower().split()) & set(q.lower().split()) for q in picked):
            picked.append(phrase)
    return ", ".join(picked[:2])


def _repeats(items: list[dict]) -> list[dict]:
    """Pairs of notes that say the same thing: filtered against distinct entities, numbered items, tense, and direction."""
    from app.services.duplicate import _directions_conflict, extract_semantic_signals

    notes = [(i, _text(i), extract_semantic_signals(_text(i))) for i in items if i.get("item_type") == "text" and not i.get("outdated")]
    found = []
    for x in range(len(notes)):
        for y in range(x + 1, len(notes)):
            (a, ta, sa), (b, tb, sb) = notes[x], notes[y]
            if (sa.identifiers or sb.identifiers) and sa.identifiers != sb.identifiers:
                continue
            if _directions_conflict(sa.directions, sb.directions):
                continue
            if sa.distinct_subjects and sb.distinct_subjects and sa.distinct_subjects.isdisjoint(sb.distinct_subjects):
                continue
            if sa.tense != sb.tense and sa.tense != "neutral" and sb.tense != "neutral":
                continue
            ka, kb = set(_keys(ta)), set(_keys(tb))
            if not ka or not kb:
                continue
            shared = ka & kb
            names = _names(ta) & _names(tb)
            ratio = len(shared) / min(len(ka), len(kb))
            if not (names and shared) and not (len(shared) >= 2 and ratio >= 0.34):
                continue
            found.append((ratio, a, b, ta, tb, shared, names))
    found.sort(key=lambda f: -f[0])
    out, seen = [], set()
    for ratio, a, b, ta, tb, shared, names in found:
        if a["id"] in seen and b["id"] in seen:
            continue
        twice = ratio >= 0.5
        out.append({
            "subject": _subject(ta, tb, shared, names) or ", ".join(sorted(shared)[:2]),
            "advice": "Written twice. Keep one." if twice else "Same subject in two notes. Could be one.",
            "kind": "duplicate" if twice else "overlap",
            "a": {"id": a["id"], "label": note_label(a)}, "b": {"id": b["id"], "label": note_label(b)},
        })
        seen.update((a["id"], b["id"]))
        if len(out) == SIMILAR_MAX:
            break
    return out


def _day(value: Optional[str]) -> Optional[date]:
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


def _text(item: dict) -> str:
    raw = (item.get("raw_text") or "").split("[AI description")[0]
    return (item.get("extracted_text") or raw or "").strip()


_KIND_NAMES = {"voice": "Voice note", "image": "Image", "pdf": "PDF", "url": "Saved link"}


def note_label(item: dict) -> str:
    """The note's own first line (or its title), short. A file is named by its file name, not by the
    app's own placeholder text ("Uploaded PNG image…", "Filename: …")."""
    if item.get("item_type") in ("voice", "image", "pdf") and not (item.get("extracted_text") or "").strip():
        name = (item.get("original_filename") or "").rsplit(".", 1)[0].replace("-", " ").replace("_", " ").strip()
        return (name[:1].upper() + name[1:]) if name else _KIND_NAMES[item["item_type"]]
    for value in (item.get("title"), _text(item)):
        line = next((ln.strip() for ln in str(value or "").splitlines() if ln.strip() and not ln.strip().startswith("[")), "")
        if line:
            return line if len(line) <= 60 else line[:59].rsplit(" ", 1)[0] + "…"
    return _KIND_NAMES.get(item.get("item_type"), "Note")


def _when(task: dict, today: date) -> str:
    d = _day(task.get("due_on"))
    if not d:
        return f"{task['priority']} priority"
    days = (d - today).days
    if days < -1:
        return f"Overdue by {-days} days"
    if days == -1:
        return "Overdue since yesterday"
    if days == 0:
        return "Due today"
    if days == 1:
        return "Due tomorrow"
    return f"Due {d.strftime('%a')} {d.day} {d.strftime('%b')}"


def build_overview(
    *,
    items: list[dict],
    tasks: list[dict],
    buckets: list[dict],
    heads_up: list[dict],
    today: date,
    organized_by: Optional[str] = None,
) -> dict:
    ready = [i for i in items if i.get("processing_status") in (None, "ready") or i.get("item_type") == "text"]
    open_tasks = [t for t in tasks if t["status"] == "open"]
    overdue = [t for t in open_tasks if (d := _day(t.get("due_on"))) and d < today]
    due_today = [t for t in open_tasks if _day(t.get("due_on")) == today]

    def urgency(t):
        d = _day(t.get("due_on"))
        when = 0 if d and d < today else 1 if d == today else 2 if d and (d - today).days == 1 else 3
        return (when, _RANK.get(t["priority"], 9), str(d or "9999"))

    focus = [{"id": t["id"], "text": t["text"], "when": _when(t, today), "priority": t["priority"]}
             for t in sorted(open_tasks, key=urgency)[:FOCUS_MAX]]

    similar = _repeats(ready)

    waiting = [{"title": h.get("short") or h["title"], "detail": f"Waiting {h['when']}" if h.get("when") else "Still waiting"}
               for h in heads_up if h.get("kind") == "waiting"]

    topics = sorted(({"name": b["name"], "count": len(b.get("notes") or [])} for b in buckets if b.get("notes")),
                    key=lambda t: -t["count"])

    cleanup, safety = [], []
    for item in ready:
        text = _text(item)
        label = note_label(item)
        if item.get("item_type") in ("voice", "image", "pdf") and not (item.get("extracted_text") or "").strip():
            cleanup.append({"id": item["id"], "label": label, "why": "No text yet" if item["item_type"] != "voice" else "No transcript yet"})
        elif _TESTISH.search(text) and len(text) < 90:
            cleanup.append({"id": item["id"], "label": label, "why": "Looks like a test"})
        if looks_like_injection(text):
            safety.append({"id": item["id"], "label": label})

    if overdue:
        first = sorted(overdue, key=urgency)[0]["text"]
        headline = f"{len(overdue)} task{'s are' if len(overdue) > 1 else ' is'} overdue. Start with “{first}”."
    elif due_today:
        headline = f"{len(due_today)} task{'s are' if len(due_today) > 1 else ' is'} due today. Start with “{due_today[0]['text']}”."
    elif open_tasks:
        headline = "Nothing is due today. A good moment to get ahead."
    else:
        headline = "Nothing waiting on you."

    return {
        "headline": headline,
        "counts": {"notes": len(ready), "topics": len(topics), "open_tasks": len(open_tasks),
                   "overdue": len(overdue), "due_today": len(due_today)},
        "focus": focus,
        "similar": similar,
        "waiting": waiting,
        "topics": topics,
        "cleanup": cleanup,
        "safety": safety,
        "organized_by": organized_by,
    }
