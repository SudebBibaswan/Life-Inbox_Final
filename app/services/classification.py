"""Versioned, owner-scoped meaning classification using the existing LLM and job queue."""
from __future__ import annotations

import hashlib
import json
import math
import os
import time
import uuid
from datetime import datetime, timezone

from sqlalchemy import and_, exists, func, inspect, or_, select, update

from app.schemas import CaptureClassificationOutput, CaptureUnderstandingOutput, InformationExtractionOutput, ClassificationCorrection
from app.engineering.telemetry import observed
from app.services import builtin_classifier

VERSION = 1
JOB_TYPE = "capture_classification"
MAX_INPUT = 12000


def _db():
    from app import database
    return database


def source(item, updates):
    """Fingerprint original/extracted text and chronological updates, never derived AI copy."""
    # Image raw_text can contain an inferred description. Classify OCR/transcript/
    # extracted document text, not an AI description masquerading as user evidence.
    if item.item_type in {"image", "pdf", "voice", "url"}:
        parts = [item.extracted_text or (item.raw_text if item.item_type != "image" else "") or ""]
    else:
        parts = [item.raw_text or ""]
    for row in updates:
        parts.append(row["content"] if isinstance(row, dict) else row.content)
    full = "\n\n".join(parts).strip()
    # Hash the exact framed source, including whitespace and update boundaries.
    # Prompt trimming must not make an actual source edit appear unchanged.
    framed = json.dumps(parts, ensure_ascii=False, separators=(",", ":"))
    return full, hashlib.sha256(framed.encode("utf-8")).hexdigest()


def _updates(session, item_id):
    db = _db()
    return session.scalars(select(db.ItemUpdateRecord).where(db.ItemUpdateRecord.item_id == item_id)
                           .order_by(db.ItemUpdateRecord.created_at, db.ItemUpdateRecord.id)).all()


def classification_view(session, item, updates=None, record=None):
    db = _db()
    record = record if record is not None else session.get(db.CaptureClassificationRecord, item.id)
    if record is None or record.owner_user_id != item.owner_user_id:
        return None
    _, current = source(item, updates if updates is not None else _updates(session, item.id))
    payload = json.loads(record.result_json) if record.result_json else {}
    override = json.loads(record.override_json) if record.override_json else {}
    stale = record.source_version != current or bool(payload and record.result_source_version != current) or bool(override and record.override_source_version != current)
    result = {**payload, **override, "status": record.status, "source_version": current,
              "classification_version": record.classification_version, "provider": record.provider,
              "model": record.model, "classified_at": record.classified_at,
              "corrected_at": record.corrected_at,
              "is_stale": stale, "user_corrected": bool(override), "error_code": record.error_code}
    if override:
        result.update(confidence=None, evidence=[], intent_summary=None,
                      explanation="Classification corrected by you.", requires_action=False,
                      requires_follow_up=False, has_deadline=False, reminder_intent=False)
    return result


def get_classification(item_id):
    db = _db()
    with db.SessionLocal() as session:
        item = db._owned_item(session, item_id, db.require_owner_id())
        return classification_view(session, item) if item else None


def _apply_builtin(row, text, version):
    """Fill a classification record with the built-in rules' answer (no model needed)."""
    built = builtin_classifier.classify(text)
    if not built:
        return False
    row.status = built["status"]
    row.error_code = None
    row.result_json = json.dumps(built["payload"], ensure_ascii=False)
    row.result_source_version = version
    row.provider, row.model = builtin_classifier.PROVIDER, builtin_classifier.MODEL
    row.classified_at = datetime.now(timezone.utc).isoformat()
    row.run_token = None
    row.processing_started_at = None
    return True


def ensure_builtin(owner_id, *, limit=500):
    """Give every saved note of this owner a meaning when no AI model is connected.

    Cheap to call often: one query finds notes that have no usable classification, and nothing else runs
    once they all have one. Notes the person corrected are left alone.
    """
    from app import llm
    if owner_id is None or llm.available():
        return 0
    db = _db()
    token = db._current_owner_id.set(owner_id)
    done = 0
    try:
        with db.SessionLocal() as session:
            have = exists().where(
                db.CaptureClassificationRecord.item_id == db.InboxItemRecord.id,
                db.CaptureClassificationRecord.status.in_(["ready", "uncertain", "unresolved", "queued", "processing"]),
            )
            ids = session.scalars(select(db.InboxItemRecord.id).where(
                db.InboxItemRecord.owner_user_id == owner_id,
                db.InboxItemRecord.processing_status == "ready",
                ~have,
            ).limit(limit)).all()
            for item_id in ids:
                item = db._owned_item(session, item_id, owner_id)
                if item is None:
                    continue
                text, version = source(item, _updates(session, item_id))
                if not text:
                    continue
                row = session.get(db.CaptureClassificationRecord, item_id)
                if row is None:
                    row = db.CaptureClassificationRecord(item_id=item_id, owner_user_id=owner_id)
                    session.add(row)
                row.source_version = version
                row.source_modified_at = item.updated_at or item.created_at
                row.classification_version = VERSION
                if row.extraction_status is None:
                    row.extraction_status, row.extraction_error_code, row.extraction_version = "unavailable", "ai_unavailable", 1
                if _apply_builtin(row, text, version):
                    done += 1
            session.commit()
    finally:
        db._current_owner_id.reset(token)
    return done


def schedule(item_id, owner_id, *, retry=False, extract=False, enqueue=True, force=False):
    """Persist metadata and enqueue in one independent transaction AFTER the original save."""
    db = _db()
    from app import llm
    token = db._current_owner_id.set(owner_id)
    try:
        available = llm.available()
        with db.SessionLocal() as session:
            item = db._owned_item(session, item_id, owner_id)
            if item is None or item.processing_status != "ready":
                return
            text, version = source(item, _updates(session, item_id))
            if not text:
                return
            row = session.get(db.CaptureClassificationRecord, item_id, with_for_update=True)
            source_changed = row is None or row.source_version != version
            if row and row.source_version == version and row.classification_version == VERSION and not force:
                lease_expired = row.status == "processing" and (row.processing_started_at or 0) < time.time()-300
                extraction_needed = extract and not (row.extraction_version == 1 and row.extraction_status in {"ready", "uncertain"}
                    and (row.extraction_source_version == version or row.extraction_override_source_version == version))
                if row.status in {"queued"} or row.status == "processing" and not (retry and lease_expired):
                    return
                replace_builtin = available and row.provider == builtin_classifier.PROVIDER
                if row.status in {"ready", "uncertain", "unresolved"} and not extraction_needed and not replace_builtin:
                    return
                if not retry:
                    return
            if row is None:
                row = db.CaptureClassificationRecord(item_id=item_id, owner_user_id=owner_id)
                session.add(row)
            row.source_version = version
            row.source_modified_at = item.updated_at or item.created_at
            row.classification_version = VERSION
            row.status = "queued" if available else "unavailable"
            row.error_code = None if available else "ai_unavailable"
            row.run_token = None
            row.processing_started_at = None
            row.extraction_status = "queued" if available else "unavailable"
            row.extraction_error_code = None if available else "ai_unavailable"
            row.extraction_version = 1
            if not available:
                _apply_builtin(row, text, version)
            from app.attention.dates import configured_timezone
            if source_changed or not row.extraction_anchor_at:
                row.extraction_anchor_at = item.updated_at or item.created_at
                row.extraction_timezone = configured_timezone().key
            from sqlalchemy import delete
            session.execute(delete(db.ExtractedMentionRecord).where(db.ExtractedMentionRecord.item_id == item_id,
                                                                 db.ExtractedMentionRecord.owner_user_id == owner_id))
            # Keep the previous result until replaced, explicitly stale if its source changed.
            if available and enqueue:
                now = datetime.now(timezone.utc).isoformat()
                key = f"classification:{VERSION}:{item_id}:{version}"
                existing_job = session.scalar(select(db.BackgroundJobRecord.id).where(
                    db.BackgroundJobRecord.owner_user_id == owner_id,
                    db.BackgroundJobRecord.job_type == JOB_TYPE,
                    db.BackgroundJobRecord.idempotency_key == key,
                    db.BackgroundJobRecord.status.in_(["pending", "processing"])).limit(1))
                if existing_job is None:
                    session.add(db.BackgroundJobRecord(owner_user_id=owner_id, job_type=JOB_TYPE,
                        payload_json=json.dumps({"item_id": item_id, "source_version": version, "extract": extract}),
                        status="pending", priority=10, attempts=0, max_attempts=3, idempotency_key=key,
                        run_at=now, created_at=now))
            session.commit()
    finally:
        db._current_owner_id.reset(token)


def entity_index_diagnostics(owner_id: int) -> dict:
    """Database-backed completeness report for one owner's structured knowledge index."""
    db = _db()
    with db.SessionLocal() as session:
        items = session.scalars(select(db.InboxItemRecord).where(db.InboxItemRecord.owner_user_id == owner_id)).all()
        rows = {row.item_id: row for row in session.scalars(select(db.CaptureClassificationRecord).where(
            db.CaptureClassificationRecord.owner_user_id == owner_id
        )).all()}
        ready = failed = stale = missing = 0
        for item in items:
            row = rows.get(item.id)
            if row is None:
                missing += 1
                continue
            _, version = source(item, _updates(session, item.id))
            if row.extraction_status == "failed":
                failed += 1
            elif row.source_version != version or row.extraction_source_version != version:
                stale += 1
            elif row.extraction_status in {"ready", "uncertain"}:
                ready += 1
            else:
                missing += 1
        mentions = session.scalar(select(func.count()).select_from(db.ExtractedMentionRecord).where(
            db.ExtractedMentionRecord.owner_user_id == owner_id
        )) or 0
        people = session.scalar(select(func.count(func.distinct(db.ExtractedMentionRecord.normalized_name))).where(
            db.ExtractedMentionRecord.owner_user_id == owner_id,
            db.ExtractedMentionRecord.kind == "people",
        )) or 0
        tasks = session.scalar(select(func.count()).select_from(db.TaskRecord).where(db.TaskRecord.owner_user_id == owner_id)) or 0
    return {"library_records": len(items), "tasks": int(tasks), "entity_mentions": int(mentions),
            "unique_people": int(people), "processed": ready, "unprocessed": missing,
            "failed": failed, "stale": stale, "complete": not (missing or failed or stale)}


def schedule_entity_backfill(owner_id: int, *, limit: int = 200) -> dict:
    """Idempotently enqueue missing, failed or stale extraction work; source content is never changed."""
    db = _db()
    with db.SessionLocal() as session:
        items = session.scalars(select(db.InboxItemRecord).where(
            db.InboxItemRecord.owner_user_id == owner_id,
            db.InboxItemRecord.processing_status == "ready",
        ).order_by(db.InboxItemRecord.id)).all()
        rows = {row.item_id: row for row in session.scalars(select(db.CaptureClassificationRecord).where(
            db.CaptureClassificationRecord.owner_user_id == owner_id
        )).all()}
        item_ids = []
        for item in items:
            row = rows.get(item.id)
            _, version = source(item, _updates(session, item.id))
            current = row and row.source_version == version and row.extraction_source_version == version
            extracted = row and row.extraction_status in {"ready", "uncertain"}
            if not (current and extracted):
                item_ids.append(item.id)
            if len(item_ids) >= limit:
                break
    before = entity_index_diagnostics(owner_id)
    for item_id in item_ids:
        schedule(item_id, owner_id, retry=True, extract=True, enqueue=True)
    return {"queued_for_evaluation": len(item_ids), "before": before, "after": entity_index_diagnostics(owner_id)}


def _threshold(name, default):
    try:
        value = float(os.getenv(name, str(default)))
        return max(0, min(1, value)) if math.isfinite(value) else default
    except ValueError:
        return default


def validate_output(raw, redacted_source):
    from app.organizer import extract_json_object
    parsed = extract_json_object(raw)
    result = CaptureClassificationOutput.model_validate({k: v for k, v in parsed.items() if k != "extraction"})
    labels = {result.primary_type, *result.secondary_types}
    for evidence in result.evidence:
        if evidence.text not in redacted_source or evidence.supports not in labels:
            raise ValueError("Unsupported classification evidence")
    supported = {e.supports for e in result.evidence}
    if not (labels - {"OTHER"}).issubset(supported):
        raise ValueError("Classification needs source evidence")
    payload = result.model_dump()
    high = _threshold("LIFE_INBOX_CLASSIFICATION_HIGH_CONFIDENCE", .85)
    medium = min(high, _threshold("LIFE_INBOX_CLASSIFICATION_MIN_CONFIDENCE", .60))
    status = "ready" if result.confidence >= high else "uncertain"
    if result.confidence < medium or result.primary_type == "OTHER":
        payload.update(primary_type="OTHER", secondary_types=[], requires_action=False,
                       requires_follow_up=False, has_deadline=False, reminder_intent=False, evidence=[],
                       intent_summary="Meaning is unresolved.", explanation="Not enough context to classify confidently.")
        status = "unresolved"
    return payload, status


def _transient(exc):
    import requests
    from app import llm
    return (isinstance(exc, (TimeoutError, ConnectionError, requests.Timeout, requests.ConnectionError))
            or getattr(exc, "status_code", 0) in {429, 500, 502, 503, 504}
            or isinstance(exc, llm.GeminiAPIError) and exc.status_code is None
            or type(exc).__name__ in {"APITimeoutError", "APIConnectionError"})


@observed("classification.process")
def process(payload, owner_id):
    db = _db()
    if owner_id is None:
        return
    owner_token = db._current_owner_id.set(owner_id)
    try:
        return _process_owned(payload, owner_id)
    except Exception as exc:
        # Existing worker logs exception messages. Do not let SQL bind parameters
        # (which can contain private extraction evidence) enter those logs.
        raise RuntimeError(f"Capture understanding failed ({type(exc).__name__})") from None
    finally:
        db._current_owner_id.reset(owner_token)


def _process_owned(job, owner_id):
    db = _db()
    from app import llm
    from app.privacy import prepare, redact
    from app.prompts import render
    item_id, expected = job["item_id"], job["source_version"]
    run_token = uuid.uuid4().hex
    with db.SessionLocal() as session:
        item = db._owned_item(session, item_id, owner_id)
        if item is None:
            return
        source_updates = _updates(session, item_id)
        text, current = source(item, source_updates)
        if current != expected:
            return  # an older queued job must never classify a newer edit
        row = session.get(db.CaptureClassificationRecord, item_id)
        cached = json.loads(row.result_json) if row and row.result_json and row.result_source_version == expected and row.provider != builtin_classifier.PROVIDER else None  # a model replaces the built-in answer
        context = json.loads(row.override_json) if row and row.override_json and row.override_source_version == expected else cached
        anchor = (row.extraction_anchor_at or row.source_modified_at if row else None) or item.updated_at or item.created_at
        zone_name = row.extraction_timezone if row else None
        claimed = session.execute(update(db.CaptureClassificationRecord).where(
            db.CaptureClassificationRecord.item_id == item_id,
            db.CaptureClassificationRecord.owner_user_id == owner_id,
            db.CaptureClassificationRecord.source_version == expected,
            or_(db.CaptureClassificationRecord.status.in_(["queued", "failed", "unavailable"]),
                and_(job.get("extract", False), db.CaptureClassificationRecord.extraction_status == "failed"),
                and_(db.CaptureClassificationRecord.status == "processing",
                     db.CaptureClassificationRecord.processing_started_at < time.time()-300)),
        ).values(status="processing", extraction_status="processing", run_token=run_token, processing_started_at=time.time()))
        session.commit()
        if claimed.rowcount != 1:
            return  # duplicate worker/replayed job; no second provider call

    result, provider, model, error_code = cached, None, None, None
    status = "unavailable"
    extracted, extraction_status, extraction_error = None, "unavailable", "ai_unavailable"
    transient = False
    try:
        from app.attention.dates import configured_timezone
        from app.organizer import extract_json_object
        from app.services import extraction
        from app.services.ai_cache import normalize_cache_text
        from app.services.ai_decision_gate import AIDecisionGate
        from app.services.ai_orchestrator import AIOrchestrator
        from app.services.token_budget import pack_prompt_context

        safe_text, _ = redact(text[:MAX_INPUT])
        if cached:
            result, status = validate_output(json.dumps(cached), safe_text)
        gate = AIDecisionGate.for_capture_classification(
            safe_text,
            llm_available=llm.available(),
        )
        if not gate.use_llm:
            error_code = "ai_unavailable" if not cached else None
        else:
            zone_key = zone_name or configured_timezone().key
            packed = pack_prompt_context(
                "capture_classification",
                query=safe_text,
                evidence_items=[json.dumps(context)] if cached and context else (),
            )

            def _build_prompt():
                if cached:
                    return render(
                        "capture_extraction",
                        schema=json.dumps(InformationExtractionOutput.model_json_schema()),
                        note=json.dumps(safe_text),
                        classification=json.dumps(context),
                    )
                return render(
                    "capture_classification",
                    schema=json.dumps(CaptureUnderstandingOutput.model_json_schema()),
                    note=json.dumps(safe_text),
                )

            def _parse_combined(raw_reply: str) -> dict:
                nonlocal result, status, extracted, extraction_status, extraction_error
                cls_res, cls_status = (result, status) if cached else validate_output(raw_reply, safe_text)
                ext_data, ext_status, ext_err = None, "failed", "invalid_output"
                try:
                    raw_obj = extract_json_object(raw_reply)
                    ext_payload = raw_obj if cached else raw_obj.get("extraction")
                    ext_data, ext_status = extraction.validate_output(
                        ext_payload,
                        safe_text,
                        anchor,
                        zone_key,
                        truncated=len(text) > MAX_INPUT,
                        mixed_sources=bool(source_updates),
                    )
                    ext_err = None
                except (ValueError, TypeError):
                    ext_status, ext_err = "failed", "invalid_output"
                return {
                    "result": cls_res,
                    "status": cls_status,
                    "extracted": ext_data,
                    "extraction_status": ext_status,
                    "extraction_error": ext_err,
                }

            orch_res = AIOrchestrator.execute(
                feature="capture_extraction" if cached else "capture_classification",
                prompt_template="capture_extraction" if cached else "capture_classification",
                prompt_version="v1" if cached else "v2",
                owner_user_id=owner_id,
                request_type=str(job.get("request_type") or "async"),
                gate_result=gate,
                cache_input={
                    "text": normalize_cache_text(safe_text),
                    "cached_cls": bool(cached),
                    "context": context or {},
                    "anchor": str(anchor or ""),
                    "zone": zone_key,
                    "mixed_sources": bool(source_updates),
                },
                source_version=str(expected),
                budget_context=packed,
                build_prompt=_build_prompt,
                parse_fn=_parse_combined,
                redact=True,
                redact_items=1,
                preview="One saved capture for classification and structured extraction",
                max_attempts=1,
            )
            if orch_res.quota_exceeded:
                provider = orch_res.provider
                model = orch_res.model_name
                status = status if cached else "unavailable"
                error_code = "quota_exceeded" if not cached else None
                extraction_status, extraction_error = "unavailable", "quota_exceeded"
            elif orch_res.ok and isinstance(orch_res.data, dict):
                provider = orch_res.provider if orch_res.provider not in {"local", "cache"} else llm.provider()
                model = orch_res.model_name if orch_res.model_name != "local" else llm.model_name()
                if not cached:
                    result = orch_res.data.get("result")
                    status = orch_res.data.get("status") or "ready"
                extracted = orch_res.data.get("extracted")
                extraction_status = orch_res.data.get("extraction_status") or "unavailable"
                extraction_error = orch_res.data.get("extraction_error")
                if len(text) > MAX_INPUT:
                    status = "uncertain" if status == "ready" else status
                    if isinstance(result, dict):
                        result["explanation"] = "Based on the first 12,000 characters. " + str(
                            result.get("explanation") or ""
                        )[:190]
            else:
                exc = orch_res.error
                raise exc if exc is not None else ValueError("classification_failed")
    except Exception as exc:
        status = status if cached else "failed"
        transient = _transient(exc)
        extraction_status = "failed"
        extraction_error = "provider_transient" if transient else "invalid_output" if isinstance(exc, ValueError) else "provider_error"
        error_code = extraction_error if not cached else None
        # Preserve a useful, explicitly-supported People index when a local model
        # is overloaded or malformed.  This never creates relationships or tasks.
        fallback = extraction.heuristic_people(safe_text)
        if fallback:
            extracted = fallback
            extraction_status = "uncertain"
            extraction_error = f"{extraction_error}_people_fallback"

    with db.SessionLocal() as session:
        item = db._owned_item(session, item_id, owner_id)
        row = session.get(db.CaptureClassificationRecord, item_id, with_for_update=True)
        if not item or not row or row.source_version != expected or row.run_token != run_token:
            return
        _, latest = source(item, _updates(session, item_id))
        if latest != expected:
            return
        row.status, row.error_code = status, error_code
        row.result_json = json.dumps(result, ensure_ascii=False) if result else None
        row.result_source_version = expected if result else None
        if not cached:
            row.provider, row.model = provider, model
            row.classified_at = datetime.now(timezone.utc).isoformat() if result else None
        row.extraction_status, row.extraction_error_code = extraction_status, extraction_error
        row.extraction_provider, row.extraction_model = provider, model
        row.extraction_json = json.dumps(extracted, ensure_ascii=False) if extracted is not None else None
        row.extraction_source_version = expected if extracted is not None else None
        row.extracted_at = datetime.now(timezone.utc).isoformat() if extracted is not None else None
        if extracted is not None:
            from app.services.extraction import resolve_entities, replace_mentions
            extracted = resolve_entities(session, extracted, owner_id)
            row.extraction_json = json.dumps(extracted, ensure_ascii=False)
            effective = json.loads(row.extraction_override_json) if row.extraction_override_json and row.extraction_override_source_version == expected else extracted
            replace_mentions(session, item, effective, expected)
            try:
                from app.services.relationships import sync_item_relationships
                sync_item_relationships(
                    session,
                    item,
                    extracted_data=effective,
                    updates=_updates(session, item_id),
                    source_version=expected,
                    provider=provider,
                    model=model,
                )
            except Exception:
                pass
        row.run_token = None
        row.processing_started_at = None
        session.commit()
    if transient:
        raise RuntimeError("Classification provider temporarily unavailable")


def correct(item_id, correction: ClassificationCorrection):
    db = _db()
    with db.SessionLocal() as session:
        item = db._owned_item(session, item_id, db.require_owner_id())
        if not item:
            return None
        _, version = source(item, _updates(session, item_id))
        if correction.source_version != version:
            raise ValueError("The note changed. Reload before correcting its classification.")
        if correction.primary_type in correction.secondary_types or len(set(correction.secondary_types)) != len(correction.secondary_types):
            raise ValueError("Intent types must be distinct")
        row = session.get(db.CaptureClassificationRecord, item_id)
        if row is None:
            row = db.CaptureClassificationRecord(item_id=item_id, owner_user_id=item.owner_user_id,
                source_version=version, classification_version=VERSION, status="unresolved")
            session.add(row)
        row.override_json = json.dumps(correction.model_dump(exclude={"source_version"}))
        row.override_source_version = version
        row.corrected_at = datetime.now(timezone.utc).isoformat()
        session.commit()
        return classification_view(session, item)


def install_hooks(session_factory, db):
    """Reuse every canonical persistence path, including import, transcript edits and updates."""
    from sqlalchemy import event

    @event.listens_for(session_factory, "after_flush")
    def collect(session, context):
        changed = session.info.setdefault("classification_changed", set())
        for obj in list(session.new) + list(session.dirty) + list(session.deleted):
            if isinstance(obj, db.InboxItemRecord):
                fields = inspect(obj).attrs
                if obj in session.new or any(fields[key].history.has_changes() for key in ("raw_text", "extracted_text", "processing_status")):
                    changed.add((obj.id, obj.owner_user_id))
            elif isinstance(obj, db.ItemUpdateRecord):
                changed.add((obj.item_id, obj.owner_user_id))

    @event.listens_for(session_factory, "after_commit")
    def enqueue(session):
        if session.in_nested_transaction():
            return
        for item_id, owner_id in session.info.pop("classification_changed", set()):
            if item_id and owner_id:
                try:
                    schedule(item_id, owner_id)
                except Exception:
                    # The original transaction already committed; never fail its response.
                    from app.engineering.telemetry import emit
                    emit("operation", "classification.enqueue", status="error", error_type="ClassificationEnqueueFailure")

    @event.listens_for(session_factory, "after_rollback")
    def rollback(session):
        if session.in_nested_transaction():
            return
        session.info.pop("classification_changed", None)
