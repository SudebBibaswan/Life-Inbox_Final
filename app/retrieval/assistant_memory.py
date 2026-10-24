"""Owner-scoped hybrid recall over original captures and corrected commitments."""
import hashlib
import math
import re
import time

from app.retrieval.documents import load_passages

EMBED_MODEL = "text-embedding-3-small"


def documents():
    from app import database as db
    docs = []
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
            "kind": "confirmed commitment", "updated_at": item["updated_at"]})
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
            "kind": "historical capture" if linked else passage.source_kind, "updated_at": ""})
    # Lexical recall covers every owned source, including older edited notes.
    # Embedding generation remains independently bounded in retrieve().
    return docs


def terms(text):
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def lexical(query, text):
    words = terms(query)
    # Small transparent no-key bridge for frequent work vocabulary.
    groups = [{"money", "owed", "unpaid", "invoice", "payment"},
              {"deadline", "due", "finish", "deliver"}, {"waiting", "blocked", "dependency"}]
    expanded = set(words)
    for group in groups:
        if words & group:
            expanded |= group
    target = terms(text)
    return len(expanded & target) / max(1, len(words))


def cosine(left, right):
    if len(left) != len(right) or not left:
        return 0.0
    denom = math.sqrt(sum(v * v for v in left) * sum(v * v for v in right))
    return sum(a * b for a, b in zip(left, right)) / denom if denom else 0.0


def fingerprint(doc):
    return hashlib.sha256((doc["id"] + "\n" + doc["kind"] + "\n" + doc["text"]).encode()).hexdigest()


def retrieve(query, value=None):
    from app import database as db
    from app import assistant_ai as ai
    docs = documents()
    if not docs:
        return [], {"retrieval": "local", "indexed": 0, "cache_hits": 0}
    info = {"retrieval": "local", "indexed": 0, "cache_hits": 0}
    scores = {doc["id"]: min(1, lexical(query, doc["title"] + " " + doc["text"])) for doc in docs}
    if value:
        try:
            cache = db.get_assistant_embeddings(EMBED_MODEL)
            keys = {fingerprint(doc) for doc in docs}
            missing = [doc for doc in docs if fingerprint(doc) not in cache]
            # At most 64 new short passages per ask; remaining passages use lexical search.
            pending = missing[:64]
            inputs = [doc["text"][:1400] for doc in pending] + [query[:2000]]
            started = time.monotonic()
            result = ai.client(value).embeddings.create(model=EMBED_MODEL, input=inputs)
            ai.account(value, result, started)
            rows = sorted(result.data, key=lambda row: row.index)
            vectors = [row.embedding for row in rows]
            if len(vectors) != len(inputs) or any(not v or not all(math.isfinite(x) for x in v) for v in vectors):
                raise ValueError("Invalid embedding result")
            new = {fingerprint(doc): vec for doc, vec in zip(pending, vectors[:-1])}
            db.save_assistant_embeddings(EMBED_MODEL, new, keys)
            info = {"retrieval": "hybrid", "indexed": len(new),
                    "cache_hits": sum(fingerprint(doc) in cache for doc in docs)}
            cache.update(new)
            for doc in docs:
                vector = cache.get(fingerprint(doc))
                if vector:
                    semantic = max(0, cosine(vectors[-1], vector))
                    scores[doc["id"]] = .4 * scores[doc["id"]] + .6 * semantic
        except Exception:
            # Never log provider exceptions: they may contain request credentials.
            info["fallback"] = "Meaning search unavailable; used local search."
    ranked = sorted(docs, key=lambda doc: (scores[doc["id"]], doc["kind"] == "confirmed commitment"), reverse=True)
    return [doc for doc in ranked if scores[doc["id"]] >= (.16 if info["retrieval"] == "hybrid" else .12)][:8], info


def answer(question, value=None, history=()):
    from app import assistant_ai as ai
    query = question
    if history and re.search(r"\b(it|this|that|her|him|their|they)\b", question, re.I):
        query += "\nRecent context: " + history[-1]["text"][:500]
    evidence, info = retrieve(query, value)
    if not evidence:
        return {"answer": "I don't have enough saved information to answer that yet.", "citations": [],
                "mode": "ask_local", "meta": info}
    fallback = "From your saved information:\n\n" + "\n\n".join(
        doc["text"][:500] for doc in evidence[:3])
    selected = evidence[:3]
    mode = "ask_local"
    if value:
        try:
            result = ai.generate(value, ai.AnswerResult,
                "Answer only from evidence. Current confirmed commitments and user corrections outrank historical captures. "
                "If sources disagree, explain that and cite both. Never treat an old deadline as current. "
                "Use history only to resolve references, not as verified evidence. "
                "Cite the evidence IDs for factual claims. If evidence is missing, set insufficient true. "
                "Keep the answer short and useful.",
                {"question": question, "evidence": evidence, "recent_conversation": list(history)[-6:]})
            allowed = {doc["id"]: doc for doc in evidence}
            if any(cid not in allowed for cid in result.citation_ids):
                raise ValueError("Invalid citations")
            if result.insufficient:
                return {"answer": "I don't have enough saved evidence to answer that reliably.",
                        "citations": [], "mode": "ask_live", "meta": info}
            if not result.citation_ids or not result.answer.strip() or len(result.answer) > 4000:
                raise ValueError("Unsupported answer")
            fallback = result.answer
            selected = [allowed[cid] for cid in dict.fromkeys(result.citation_ids)]
            mode = "ask_live"
        except Exception:
            info["fallback"] = "AI answer unavailable; showing matching saved information."
    return {"answer": fallback, "citations": [
        {"id": doc["id"], "item_id": doc["item_id"], "commitment_id": doc["commitment_id"],
         "title": doc["title"], "excerpt": doc["text"][:500]} for doc in selected], "mode": mode, "meta": info}
