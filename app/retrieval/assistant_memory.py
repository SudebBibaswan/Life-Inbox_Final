"""Owner-scoped hybrid recall over original captures and corrected commitments."""
import hashlib
import math
import re
import time

from app.retrieval.documents import load_passages
from app.harness import record_version, recovery, provider_call
from app.retrieval import answer_quality as quality

EMBED_MODEL = "text-embedding-3-small"


def documents():
    from app import database as db
    docs = []
    sources = {i["id"]: i for i in db.list_items_from_db(limit=None)}
    confirmed = [i for i in db.list_commitments() if i["status"] != "proposed"]
    current_by_source = {}
    for item in confirmed:
        for source_id in [item["source_item_id"], item["details"].get("latest_update_source_id")]:
            if source_id:
                current_by_source.setdefault(source_id, []).append(item)
        text = (f"{item['title']} | Context: {item['context']} | State: {item['status']} | "
                f"Due: {item['due_on'] or 'unset'} | Kind: {item['kind']} | "
                f"Waiting on: {item['details'].get('dependency', '')}")
        docs.append({"id": f"commitment-{item['id']}", "item_id": item["source_item_id"],
            "commitment_id": item["id"], "title": item["title"], "text": text,
            "kind": "confirmed commitment", "updated_at": item["updated_at"],
            "record_type": "commitment", "record_id": item["id"], "version": record_version("commitment", item),
            "content": item["title"] + (". " + item["context"] if item["context"] else ''),
            "due_on": item["due_on"], "date_confirmed": True, "status": item["status"]})
    for task in db.list_tasks_from_db("all"):
        source_ids = [sid for sid in task["source_item_ids"] if sid in sources]
        text = (f"{task['text']} | State: {task['status']} | "
                f"{'Confirmed' if task['timing_confirmed'] else 'Suggested, unconfirmed'} due: {task['due_on'] or 'unset'} | "
                f"In-app reminder: {task['reminder_at'] or 'unset'} | Snoozed until: {task['snoozed_until'] or 'unset'}")
        docs.append({"id": f"task-{task['id']}", "item_id": source_ids[0] if source_ids else None,
            "commitment_id": None, "task_id": task["id"], "title": task["text"], "text": text,
            "kind": "stored task (AI-derived wording; dates need confirmation unless marked confirmed)",
            "updated_at": task["updated_at"], "record_type": "task", "record_id": task["id"],
            "version": record_version("task", task), "content": task["text"],
            "due_on": task["due_on"], "date_confirmed": task["timing_confirmed"],
            "reminder_at": task["reminder_at"], "status": task["status"]})
    confirmed_by_id = {i["id"]: i for i in confirmed}
    for work in db.list_work_sessions():
        parent = confirmed_by_id.get(work["commitment_id"])
        if not parent:
            continue
        docs.append({"id": f"session-{work['id']}", "item_id": parent["source_item_id"],
            "commitment_id": parent["id"], "session_id": work["id"], "title": parent["title"],
            "text": f"Work session for {parent['title']} | State: {work['state']} | Start: {work['starts_at']} | "
                    f"Minutes: {work['minutes']} | First step: {work['first_step']} | "
                    f"Email reminder requested: {bool(work['email_reminder'])}. This is not proof of delivery.",
            "kind": "user-approved work session", "updated_at": work["updated_at"],
            "record_type": "session", "record_id": work["id"], "version": record_version("session", work),
            "parent_version": record_version("commitment", parent), "content": parent["title"],
            "starts_at": work["starts_at"], "status": work["state"]})
    chunk_counts = {}
    for passage in load_passages(processing_status="ready"):
        index = chunk_counts.get(passage.item_id, 0)
        chunk_counts[passage.item_id] = index + 1
        linked = current_by_source.get(passage.item_id, [])
        note = ""
        if linked:
            note = "\nHistorical source. Current user-confirmed records: " + "; ".join(
                f"{i['title']} ({i['status']}, due {i['due_on'] or 'unset'})" for i in linked)
        docs.append({"id": f"item-{passage.item_id}-{index}", "item_id": passage.item_id,
            "commitment_id": None, "title": passage.title, "text": passage.passage + note,
            "kind": "historical capture" if linked else passage.source_kind,
            "updated_at": sources[passage.item_id]["updated_at"],
            "record_type": "item", "record_id": passage.item_id,
            "version": record_version("item", sources[passage.item_id]), "content": passage.passage,
            "superseded_by": [i["id"] for i in linked]})
    # Lexical recall covers every owned source, including older edited notes.
    # Embedding generation remains independently bounded in retrieve().
    return docs


def terms(text):
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def lexical(query, text):
    return quality.relevance(quality.question(query), text)


def cosine(left, right):
    if len(left) != len(right) or not left:
        return 0.0
    denom = math.sqrt(sum(v * v for v in left) * sum(v * v for v in right))
    return sum(a * b for a, b in zip(left, right)) / denom if denom else 0.0


def fingerprint(doc):
    return hashlib.sha256(("content-v2\n" + doc["id"] + "\n" + doc["kind"] + "\n" + doc["text"] + "\n" + doc["content"]).encode()).hexdigest()


def retrieve(query, value=None):
    from app import database as db
    from app import assistant_ai as ai
    docs = documents()
    if not docs:
        return [], {"retrieval": "local", "indexed": 0, "cache_hits": 0}
    info = {"retrieval": "local", "indexed": 0, "cache_hits": 0}
    profile = quality.question(query)
    scores = {doc["id"]: lexical(query, doc["content"]) for doc in docs}
    eligible = {doc["id"] for doc in docs if scores[doc["id"]] > 0}
    if not eligible:
        info["relevance"] = "no_match"
        return [], info
    if value:
        try:
            embed_model = "gemini-embedding-001" if value.provider == "gemini" else EMBED_MODEL
            cache = db.get_assistant_embeddings(embed_model)
            keys = {fingerprint(doc) for doc in docs}
            missing = [doc for doc in docs if fingerprint(doc) not in cache]
            # At most 64 new short passages per ask; remaining passages use lexical search.
            pending = missing[:64]
            inputs = [doc["content"][:1400] for doc in pending] + [query[:2000]]
            started = time.monotonic()
            result = provider_call("embeddings", lambda: ai.client(value).embeddings.create(model=embed_model, input=inputs))
            ai.account(value, result, started)
            rows = sorted(result.data, key=lambda row: row.index)
            vectors = [row.embedding for row in rows]
            if len(vectors) != len(inputs) or any(not v or not all(math.isfinite(x) for x in v) for v in vectors):
                raise ValueError("Invalid embedding result")
            new = {fingerprint(doc): vec for doc, vec in zip(pending, vectors[:-1])}
            db.save_assistant_embeddings(embed_model, new, keys)
            info = {"retrieval": "hybrid", "indexed": len(new),
                    "cache_hits": sum(fingerprint(doc) in cache for doc in docs)}
            cache.update(new)
            for doc in docs:
                vector = cache.get(fingerprint(doc))
                if vector:
                    semantic = max(0, cosine(vectors[-1], vector))
                    scores[doc["id"]] = .75 * scores[doc["id"]] + .25 * semantic
        except Exception as error:
            # Never log provider exceptions: they may contain request credentials.
            info["fallback"] = "Meaning search unavailable; used local search."
            info["recovery"] = recovery(error, "Local keyword search; meaning matching is unavailable.")
    ranked = sorted((doc for doc in docs if doc["id"] in eligible),
        key=lambda doc: (scores[doc["id"]] + (.4 if profile.facet == 'session' and doc["record_type"] == 'session' or
            profile.facet == 'reminder' and doc.get('reminder_at') else .15 if doc["record_type"] == "commitment" else 0),
                         doc["record_type"] == "commitment"), reverse=True)
    selected, seen_sources, seen_text = [], set(), set()
    for doc in ranked:
        content = quality.passage(profile, doc["content"])
        if not content:
            continue
        source_key = doc["item_id"] or (doc["record_type"], doc["record_id"])
        text_key = ' '.join(re.findall(r'\w+', content.casefold()))
        if source_key in seen_sources or text_key in seen_text:
            continue
        selected.append({**doc, "answer_content": content})
        seen_sources.add(source_key); seen_text.add(text_key)
    info["relevance"] = "matched" if selected else "no_match"
    return selected[:8], info


def answer(question, value=None, history=()):
    from app.retrieval.memory_response import answer as respond
    return respond(question, value, history)
