"""Evidence validation, temporal normalization and indexed mentions for capture understanding.

Provider execution stays in classification.py: this is not a second AI pipeline.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, select

from app.schemas import InformationExtractionOutput

VERSION = 1
ENTITY_KINDS = ("people", "organisations", "places", "projects", "products", "events")

_PERSON_STOP_WORDS = {"A", "An", "And", "As", "At", "But", "For", "Friday", "From", "He", "Her", "I", "If", "In", "It", "Monday", "My", "On", "Or", "Our", "Saturday", "Sunday", "The", "This", "Thursday", "To", "Tuesday", "We", "Wednesday", "When", "With", "You"}


def heuristic_people(text: str) -> dict:
    """Conservative local-only fallback for explicit person names when the model fails.

    This deliberately indexes only obvious names in relationship/speech contexts;
    it never attempts commitments, identity merging, or other inferred facts.
    """
    people, seen = [], set()
    patterns = (
        r"\b(?:with|to|from|for|by|and)\s+((?:Professor\s+)?[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)\b",
        r"\b(?:promised|called|met|told|emailed|messaged)\s+((?:Professor\s+)?[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)\b",
        r"\b((?:Professor\s+)?[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)\s+(?:said|asked|promised|shared|sent|replied|will|has|had|is|was)\b",
    )
    for pattern in patterns:
        for match in re.finditer(pattern, text):
            name = match.group(1).strip()
            if name in _PERSON_STOP_WORDS or normalize_name(name) in seen:
                continue
            seen.add(normalize_name(name))
            people.append({"name": name, "evidence": match.group(0), "confidence": 0.55, "basis": "explicit"})
    return {"people": people} if people else {}


def normalize_name(name):
    return "".join(c for c in unicodedata.normalize("NFKC", name).casefold() if c.isalnum())


def temporal(value, anchor_at, zone_name):
    from app.services.date_validation import DateValidationService
    zone = ZoneInfo(zone_name)
    anchor = datetime.fromisoformat(anchor_at.replace("Z", "+00:00"))
    if anchor.tzinfo is None:
        anchor = anchor.replace(tzinfo=zone)
    ref = anchor.astimezone(zone).date()
    expression = value["original_expression"]
    checked = DateValidationService.validate_date_time_expression(expression, reference_date=ref, tz=zone)
    output = {**value, "timezone": zone_name, "reference_date": ref.isoformat(),
              "status": "requires_resolution", "resolved_date": None, "resolved_time": None, "resolved_datetime": None}
    if not checked.is_valid:
        output.update(status="invalid", validation_note=checked.error_message)
    elif re.search(r"\b(?:UTC|GMT|PST|PDT|EST|EDT|CST|CDT|MST|MDT|IST|CET|CEST|BST|JST|AEST|AEDT)\b|[+-]\d{2}:?\d{2}\b|\d{4}-\d{2}-\d{2}T", expression, re.I):
        output["validation_note"] = "Explicit timezone/ISO-time expression preserved; confirm timezone-aware resolution."
    elif value["kind"] in {"recurrence", "time_range"}:
        output["validation_note"] = "Expression preserved; recurrence/range expansion needs confirmation."
    elif value["kind"] == "time":
        # Existing task parser attaches an implicit day to a bare time; extraction must not.
        output["resolved_time"] = checked.resolved_time.isoformat() if checked.resolved_time else None
        output["status"] = "time_only" if checked.resolved_time else "requires_resolution"
    elif checked.has_date and checked.resolved_date:
        uncertain = checked.is_ambiguous or checked.confidence != "high"
        output["status"] = "requires_confirmation" if uncertain else "resolved"
        output["resolved_date"] = checked.resolved_date.isoformat()
        if checked.resolved_time:
            output["resolved_time"] = checked.resolved_time.isoformat()
            local = datetime.combine(checked.resolved_date, checked.resolved_time, zone)
            if local.utcoffset() != local.replace(fold=1).utcoffset():
                output["status"] = "requires_confirmation"
                output["validation_note"] = "Clock time falls in a daylight-saving transition; confirm the intended instant."
            else:
                output["resolved_datetime"] = local.isoformat()
        if uncertain:
            output["validation_note"] = checked.clarification_prompt or "Proposed date, not confirmed."
    return output


def validate_output(payload, text, anchor_at, zone_name, *, truncated=False, mixed_sources=False):
    """Reject ungrounded records/attributes; keep contradictory statements independently."""
    model = InformationExtractionOutput.model_validate(payload)
    if not payload:
        return {}, "ready"  # explicit empty extraction is a valid no-findings result
    data = model.model_dump(exclude_none=True)
    result = {}
    uncertain = truncated
    for kind, entries in data.items():
        if not entries:
            continue
        cleaned, seen = [], set()
        for entry in entries:
            evidence = entry["evidence"]
            if evidence not in text:
                raise ValueError("Extraction evidence is not in the supplied source")
            for field in ("name", "workstream", "responsible_person", "recipient", "related_project", "deadline", "original_expression", "value", "unit"):
                literal = entry.get(field)
                supported = literal.casefold() in evidence.casefold() if literal else True
                if field == "name" and literal:
                    supported |= normalize_name(literal) in normalize_name(evidence)
                if literal and not supported:
                    raise ValueError("Extracted attribute is not supported by its evidence")
            if kind == "relationships":
                for end_type_key, end_label_key in (("source_type", "source_label"), ("target_type", "target_label")):
                    end_type = entry.get(end_type_key)
                    end_label = entry.get(end_label_key) or ""
                    if end_type in {"person", "organisation", "project", "reason", "alternative"} and end_label:
                        ok_lit = end_label.casefold() in evidence.casefold() or normalize_name(end_label) in normalize_name(evidence)
                        if not ok_lit:
                            raise ValueError("Relationship entity label must be grounded in its evidence")
                    if end_label and re.fullmatch(r"\[(?:email|phone|key|number) hidden\]", end_label):
                        raise ValueError("A redaction placeholder is not a relationship entity")
                if re.search(r"\?|\b(maybe|perhaps|might|could we|should we|considering|not sure|whether|undecided)\b", evidence, re.I):
                    entry["status"] = "UNCERTAIN"
                    entry["confidence"] = min(float(entry.get("confidence", 0.6)), 0.65)
                if entry.get("relation_type") == "USER_ACCEPTED_INVITATION" and entry.get("basis") == "inferred":
                    entry["status"] = "UNCERTAIN"
            if entry.get("name") and not normalize_name(entry["name"]):
                raise ValueError("Entity name needs meaningful characters")
            if entry.get("name") and re.fullmatch(r"\[(?:email|phone|key|number) hidden\]", entry["name"]):
                raise ValueError("A redaction placeholder is not an entity identity")
            if kind == "decisions":
                # A tentative statement cannot become an asserted decision. This is a
                # validation guardrail, not an alternate classification/extraction engine.
                if entry["status"] == "confirmed" and re.search(r"\b(maybe|perhaps|might|could|consider|should)\b", evidence, re.I):
                    entry["status"] = "tentative"
                if re.search(r"\?|\b(whether|undecided|not decided|figure out|decide between)\b", evidence, re.I):
                    entry["status"] = "unresolved"
                if entry["status"] == "confirmed" and (entry["basis"] == "inferred" or entry["confidence"] < .85):
                    entry["status"] = "uncertain"
                if entry.get("reason") and entry["reason"].casefold() not in evidence.casefold():
                    raise ValueError("Decision reason needs literal source support")
            if kind == "questions":
                entry["status"] = "unresolved"
            if entry["basis"] == "inferred" or entry["confidence"] < .85:
                uncertain = True
                entry["uncertain"] = True
            entry["evidence_start"] = text.index(evidence)
            entry["evidence_end"] = text.index(evidence)+len(evidence)
            entry["evidence_basis"] = "redacted_source"
            if kind == "dates":
                entry = temporal(entry, anchor_at, zone_name)
                if mixed_sources and entry["status"] != "invalid" and entry["kind"] not in {"time", "time_range", "recurrence"} and not re.search(r"\b\d{4}\b", entry["original_expression"]):
                    entry.update(status="requires_resolution", resolved_date=None, resolved_datetime=None,
                        validation_note="This note includes dated updates; confirm which source date the relative expression refers to.")
                uncertain |= entry["status"] != "resolved"
            signature = json.dumps(entry, sort_keys=True)
            if signature not in seen:
                cleaned.append(entry)
                seen.add(signature)
        result[kind] = cleaned
    if truncated:
        result["coverage_note"] = "Based on the first 12,000 characters only."
    return result, "uncertain" if uncertain else "ready"


def resolve_entities(session, data, owner_id):
    from app import database as db
    topics = session.scalars(select(db.TopicRecord).where(db.TopicRecord.owner_user_id == owner_id,
        ~db.TopicRecord.name.in_(db.DEFAULT_TOPIC_NAMES))).all()
    for kind in ENTITY_KINDS:
        for entry in data.get(kind, []):
            entry.pop("canonical_key", None)
            entry.pop("topic_id", None)
            normalized = normalize_name(entry["name"])
            if kind == "people":
                # The app has no verified person directory. Even repeated first names
                # remain separate mentions, never an automatically merged identity.
                entry["resolution_status"] = "unresolved_identity"
                continue
            matches = [t for t in topics if normalize_name(t.name) == normalized] if kind == "projects" else []
            if len(matches) == 1 and entry["basis"] == "explicit" and entry["confidence"] >= .85:
                entry.update(topic_id=matches[0].id, canonical_key=f"topic:{matches[0].id}", resolution_status="existing_topic_name_match")
            else:
                known = set(session.scalars(select(db.ExtractedMentionRecord.canonical_key).where(
                    db.ExtractedMentionRecord.owner_user_id == owner_id, db.ExtractedMentionRecord.kind == kind,
                    db.ExtractedMentionRecord.normalized_name == normalized,
                    db.ExtractedMentionRecord.canonical_key.is_not(None)).limit(2)).all())
                digest = hashlib.sha256(f"{owner_id}:{kind}:{normalized}".encode()).hexdigest()[:24]
                entry.update(canonical_key=next(iter(known)) if len(known)==1 else f"label:{digest}", resolution_status="normalized_label_only")
    return data


def replace_mentions(session, item, data, source_version):
    from app import database as db
    session.execute(delete(db.ExtractedMentionRecord).where(db.ExtractedMentionRecord.item_id == item.id,
                                                          db.ExtractedMentionRecord.owner_user_id == item.owner_user_id))
    seen = set()
    for kind in ENTITY_KINDS:
        for entry in data.get(kind, []):
            if entry.get("basis") != "explicit" or entry.get("confidence", 0) < .60:
                continue  # inferred identities never enter the reliable name index
            key = hashlib.sha256(f'{kind}:{entry["name"]}:{entry["evidence"]}'.encode()).hexdigest()
            if key in seen:
                continue
            seen.add(key)
            session.add(db.ExtractedMentionRecord(item_id=item.id, owner_user_id=item.owner_user_id,
                source_version=source_version, mention_key=key, kind=kind, name=entry["name"],
                normalized_name=normalize_name(entry["name"]), canonical_key=entry.get("canonical_key"), evidence=entry["evidence"]))


def view(session, item, updates=None, record=None):
    from app import database as db
    from app.services.classification import source, _updates
    row = record if record is not None else session.get(db.CaptureClassificationRecord, item.id)
    if not row or row.owner_user_id != item.owner_user_id or row.extraction_status is None:
        return None
    _, current = source(item, updates if updates is not None else _updates(session, item.id))
    corrected = bool(row.extraction_override_json)
    version = row.extraction_override_source_version if corrected else row.extraction_source_version
    data = json.loads(row.extraction_override_json if corrected else row.extraction_json or "{}")
    return {"source_record_id": item.id, "source_version": current, "extraction_version": row.extraction_version or VERSION,
        "status": row.extraction_status, "extracted_at": row.extracted_at, "provider": row.extraction_provider,
        "model": row.extraction_model, "is_stale": version != current if data or corrected else row.source_version != current,
        "user_corrected": corrected, "corrected_at": row.extraction_corrected_at,
        "error_code": row.extraction_error_code, "data": data}


def get(item_id):
    from app import database as db
    with db.SessionLocal() as session:
        item = db._owned_item(session, item_id, db.require_owner_id())
        return view(session, item) if item else None


class SourceConflict(ValueError):
    pass


def correct(item_id, correction):
    from app import database as db
    from app.privacy import redact
    from app.attention.dates import configured_timezone
    from app.services.classification import source, _updates
    with db.SessionLocal() as session:
        item = db._owned_item(session, item_id, db.require_owner_id())
        if not item:
            return None
        updates = _updates(session, item_id)
        text, version = source(item, updates)
        if version != correction.source_version:
            raise SourceConflict("The note changed. Reload before correcting extraction.")
        row = session.get(db.CaptureClassificationRecord, item_id)
        if not row:
            row = db.CaptureClassificationRecord(item_id=item_id, owner_user_id=item.owner_user_id,
                source_version=version, classification_version=1, status="unresolved")
            session.add(row)
        zone = row.extraction_timezone or configured_timezone().key
        anchor = row.extraction_anchor_at or item.updated_at or item.created_at
        safe, _ = redact(text[:12000])
        data, _ = validate_output(correction.extraction.model_dump(), safe, anchor, zone, mixed_sources=bool(updates))
        data = resolve_entities(session, data, item.owner_user_id)
        row.extraction_override_json = json.dumps(data, ensure_ascii=False)
        row.extraction_override_source_version = version
        row.extraction_corrected_at = datetime.now(timezone.utc).isoformat()
        row.extraction_status = "ready"
        row.extraction_version = VERSION
        row.extraction_error_code = None
        replace_mentions(session, item, data, version)
        try:
            from app.services.relationships import sync_item_relationships
            sync_item_relationships(session, item, extracted_data=data, updates=updates, source_version=version, provider="user")
        except Exception:
            pass
        session.commit()
        return view(session, item)


def clear_correction(item_id, expected):
    from app import database as db
    from app.services.classification import source, _updates
    with db.SessionLocal() as session:
        item = db._owned_item(session, item_id, db.require_owner_id())
        if not item:
            return None
        _, version = source(item, _updates(session, item_id))
        if version != expected:
            raise SourceConflict("The note changed. Reload before clearing corrections.")
        row = session.get(db.CaptureClassificationRecord, item_id)
        if not row:
            return None
        row.extraction_override_json = row.extraction_override_source_version = row.extraction_corrected_at = None
        data = json.loads(row.extraction_json or "{}") if row.extraction_source_version == version else {}
        replace_mentions(session, item, data, version)
        try:
            from app.services.relationships import sync_item_relationships
            sync_item_relationships(
                session,
                item,
                extracted_data=data or None,
                updates=_updates(session, item_id),
                source_version=version,
            )
        except Exception:
            pass
        session.commit()
        return view(session, item)


def find_mentions(name, kind=None, *, limit=50, offset=0):
    from app import database as db
    owner = db.require_owner_id()
    query = (select(db.ExtractedMentionRecord, db.InboxItemRecord)
        .join(db.InboxItemRecord, db.InboxItemRecord.id == db.ExtractedMentionRecord.item_id)
        .join(db.CaptureClassificationRecord, db.CaptureClassificationRecord.item_id == db.InboxItemRecord.id)
        .where(db.ExtractedMentionRecord.owner_user_id == owner, db.InboxItemRecord.owner_user_id == owner,
               db.CaptureClassificationRecord.owner_user_id == owner,
               db.ExtractedMentionRecord.source_version == db.CaptureClassificationRecord.source_version,
               db.ExtractedMentionRecord.normalized_name == normalize_name(name)))
    if kind:
        query = query.where(db.ExtractedMentionRecord.kind == kind)
    with db.SessionLocal() as session:
        rows = session.execute(query.order_by(db.ExtractedMentionRecord.id).offset(offset).limit(limit+1)).all()
        results = []
        for mention, item in rows[:limit]:
            metadata = view(session, item)
            if metadata and not metadata["is_stale"]:
                results.append({"item_id": item.id, "kind": mention.kind, "name": mention.name,
                    "canonical_key": mention.canonical_key, "evidence": mention.evidence,
                    "source_version": mention.source_version, "identity_notice": "Name match is not proof of person identity"})
        return {"mentions": results, "next_offset": offset+limit if len(rows)>limit else None}


def list_entity_index(kind: str, *, limit: int = 100) -> list[dict]:
    """Owner-scoped entity index built from current, non-stale extraction mentions."""
    from app import database as db

    if kind not in ENTITY_KINDS:
        raise ValueError("Unsupported entity kind.")
    owner = db.require_owner_id()
    with db.SessionLocal() as session:
        rows = session.execute(
            select(
                db.ExtractedMentionRecord.name,
                db.ExtractedMentionRecord.normalized_name,
                func.count(func.distinct(db.ExtractedMentionRecord.item_id)).label("source_count"),
                func.max(db.InboxItemRecord.updated_at).label("last_mentioned_at"),
            )
            .join(db.InboxItemRecord, db.InboxItemRecord.id == db.ExtractedMentionRecord.item_id)
            .join(db.CaptureClassificationRecord, db.CaptureClassificationRecord.item_id == db.InboxItemRecord.id)
            .where(
                db.ExtractedMentionRecord.owner_user_id == owner,
                db.ExtractedMentionRecord.kind == kind,
                db.InboxItemRecord.owner_user_id == owner,
                db.CaptureClassificationRecord.owner_user_id == owner,
                db.ExtractedMentionRecord.source_version == db.CaptureClassificationRecord.source_version,
            )
            .group_by(db.ExtractedMentionRecord.normalized_name)
            .order_by(func.count(func.distinct(db.ExtractedMentionRecord.item_id)).desc(), db.ExtractedMentionRecord.name.asc())
            .limit(limit)
        ).all()
    return [
        {"name": row.name, "normalized_name": row.normalized_name, "source_count": int(row.source_count or 0),
         "last_mentioned_at": row.last_mentioned_at}
        for row in rows
    ]


def list_people_for_project(project_name: str, *, limit: int = 100) -> list[dict]:
    """Return explicit people and a project co-mentioned in the same current source.

    This is a scoped view of the entity index, not identity resolution: sharing a
    source with a project means "mentioned in this project context", not that the
    person is globally the same individual as another matching name.
    """
    from app import database as db

    owner = db.require_owner_id()
    project_items = (
        select(db.ExtractedMentionRecord.item_id)
        .join(db.InboxItemRecord, db.InboxItemRecord.id == db.ExtractedMentionRecord.item_id)
        .join(db.CaptureClassificationRecord, db.CaptureClassificationRecord.item_id == db.InboxItemRecord.id)
        .where(
            db.ExtractedMentionRecord.owner_user_id == owner,
            db.ExtractedMentionRecord.kind == "projects",
            db.ExtractedMentionRecord.normalized_name == normalize_name(project_name),
            db.InboxItemRecord.owner_user_id == owner,
            db.CaptureClassificationRecord.owner_user_id == owner,
            db.ExtractedMentionRecord.source_version == db.CaptureClassificationRecord.source_version,
        )
    )
    with db.SessionLocal() as session:
        rows = session.execute(
            select(
                db.ExtractedMentionRecord.name,
                db.ExtractedMentionRecord.normalized_name,
                func.count(func.distinct(db.ExtractedMentionRecord.item_id)).label("source_count"),
                func.max(db.InboxItemRecord.updated_at).label("last_mentioned_at"),
            )
            .join(db.InboxItemRecord, db.InboxItemRecord.id == db.ExtractedMentionRecord.item_id)
            .join(db.CaptureClassificationRecord, db.CaptureClassificationRecord.item_id == db.InboxItemRecord.id)
            .where(
                db.ExtractedMentionRecord.owner_user_id == owner,
                db.ExtractedMentionRecord.kind == "people",
                db.ExtractedMentionRecord.item_id.in_(project_items),
                db.InboxItemRecord.owner_user_id == owner,
                db.CaptureClassificationRecord.owner_user_id == owner,
                db.ExtractedMentionRecord.source_version == db.CaptureClassificationRecord.source_version,
            )
            .group_by(db.ExtractedMentionRecord.normalized_name)
            .order_by(func.count(func.distinct(db.ExtractedMentionRecord.item_id)).desc(), db.ExtractedMentionRecord.name.asc())
            .limit(limit)
        ).all()
    return [
        {"name": row.name, "normalized_name": row.normalized_name, "source_count": int(row.source_count or 0),
         "last_mentioned_at": row.last_mentioned_at}
        for row in rows
    ]


def context_summary(metadata):
    """Bound prompt context; extraction is never independent citation evidence."""
    if not metadata or metadata.get("is_stale"):
        return None
    context, budget = {}, 1200
    for kind, entries in metadata.get("data", {}).items():
        if not isinstance(entries, list):
            continue
        for entry in entries[:2]:
            compact = {k: entry[k] for k in ("name", "role", "description", "original_expression", "value", "status",
                "responsible_person", "recipient", "deadline", "related_project", "reason", "resolved_date", "resolved_time",
                "timezone", "reference_date", "evidence") if entry.get(k) is not None}
            compact = {k: str(v)[:120] for k, v in compact.items()}
            size = len(json.dumps(compact))
            if size > budget:
                return context
            context.setdefault(kind, []).append(compact)
            budget -= size
    return context


def matches_entity(query, metadata, passage):
    if not metadata or metadata.get("is_stale"):
        return False
    # Ask questions usually contain the name inside a sentence, not as the
    # entire query. Match a whole token sequence so "Rahul" can be found in
    # "What did I do with Rahul?" without confusing it with "Rahulya".
    query_tokens = re.findall(r"[a-z0-9]+", unicodedata.normalize("NFKC", query).casefold())
    if not query_tokens:
        return False
    for kind in ENTITY_KINDS:
        for entry in metadata.get("data", {}).get(kind, []):
            if entry.get("basis") != "explicit":
                continue
            normalized_name = normalize_name(entry.get("name", ""))
            passage_tokens = re.findall(r"[a-z0-9]+", unicodedata.normalize("NFKC", passage).casefold())
            name_tokens = re.findall(r"[a-z0-9]+", unicodedata.normalize("NFKC", entry.get("name", "")).casefold())
            if not name_tokens or not any(passage_tokens[index:index + len(name_tokens)] == name_tokens
                                          for index in range(len(passage_tokens) - len(name_tokens) + 1)):
                continue
            if any(normalize_name(token) == normalized_name for token in query_tokens):
                return True  # also allow fused aliases such as "MastersUnion"
            if not name_tokens or len(name_tokens) > len(query_tokens):
                continue
            if any(query_tokens[index:index + len(name_tokens)] == name_tokens
                   for index in range(len(query_tokens) - len(name_tokens) + 1)):
                return True
    return False
