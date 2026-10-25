"""A deliberately bounded assistant: save, propose, recall, and prepare."""
import logging
import re
from app.timestamps import utc_now_iso

from fastapi import APIRouter, HTTPException, Request, Response

from app.attention.dates import parse_timing_phrase, today_in_configured_tz
from app.schemas import AssistantMessageCreate, CommitmentUpdate, AssistantAISettings, AssistantDraftRequest

router = APIRouter(prefix="/api/assistant", tags=["assistant"])
logger = logging.getLogger(__name__)


def _finish_exchange(*args, **kwargs):
    from app import database as db
    try:
        return db.finish_assistant_exchange(*args, **kwargs)
    except HTTPException:
        raise
    except Exception:
        logger.error('Assistant finalization failed; no personal content logged')
        raise HTTPException(500, 'Your original message may already be saved, but processing could not finish. Refresh before retrying with the same submission.') from None


@router.get("/settings")
def settings():
    from app.attention.dates import configured_timezone
    from app.timestamps import display_timezone
    return {"timezone": str(configured_timezone()), "display_timezone": display_timezone(),
            "reminder_delivery": "in_app", "timestamp_storage": "UTC"}


@router.get("/activity")
def activity(response: Response):
    from app import database as db
    response.headers["Cache-Control"] = "no-store"
    return db.list_activity_history()


@router.post("/activity/clear")
def clear_activity(payload: dict, request: Request):
    from app import database as db
    from urllib.parse import urlparse
    db.require_owner_id()
    origin = request.headers.get("origin")
    if request.headers.get("sec-fetch-site") == "cross-site" or (
        origin and (urlparse(origin).netloc != request.url.netloc or urlparse(origin).scheme != request.url.scheme)
    ):
        raise HTTPException(403, "Clear activity from this application.")
    if payload.get("confirm") is not True:
        raise HTTPException(400, "Confirm before clearing your activity history.")
    try:
        return db.clear_activity_history()
    except Exception:
        raise HTTPException(500, "Unable to clear activity. Please try again.") from None


@router.get("/ai/settings")
def ai_settings(request: Request, response: Response):
    from app import assistant_ai as ai
    response.headers["Cache-Control"] = "no-store"
    return ai.status(request)


@router.post("/ai/settings")
async def connect_ai(request: Request, response: Response):
    from starlette.concurrency import run_in_threadpool
    from app import assistant_ai as ai
    ai.local_settings_request(request)
    try:
        payload = AssistantAISettings.model_validate(await request.json())
    except Exception:
        # Validation errors must not echo a secret input back to the browser.
        raise HTTPException(422, "Enter a valid key, model name, and consent choice.") from None
    if not payload.consent:
        raise HTTPException(400, "Please confirm that selected content can be sent to the selected AI provider.")
    try:
        if payload.provider == "gemini":
            tested = await run_in_threadpool(ai.test_key, payload.api_key.strip(), payload.model, "gemini")
        else:
            tested = await run_in_threadpool(ai.test_key, payload.api_key.strip(), payload.model)
    except Exception as error:
        from app.ai_diagnostics import connection_error_response
        return connection_error_response(error, payload.api_key.strip(), provider=payload.provider)
    try:
        ai.remember(request, response, payload.api_key.strip(), payload.model, tested)
    except HTTPException:
        raise
    except Exception as error:
        from app.ai_diagnostics import connection_error_response
        return connection_error_response(error, payload.api_key.strip(), "credential_storage", provider=payload.provider)
    response.headers["Cache-Control"] = "no-store"
    return {"connected": True, "provider": payload.provider, "model": payload.model, "mode": "live", "notice": tested.connection_notice}


@router.delete("/ai/settings")
def disconnect_ai(request: Request, response: Response):
    from app import assistant_ai as ai
    ai.local_settings_request(request)
    ai.forget(request, response)
    return {"connected": False, "mode": "local"}

_ACTION = re.compile(
    r"^(?:(?:please|also|then)\s+)?(?:send|submit|finish|prepare|pay|renew|buy|book|"
    r"schedule|call|email|follow[ -]up)\b|"
    r"\b(?:remind me|remember to|need to|i(?:'ll| will)|waiting (?:for|on))\b", re.I)
_TIMING = re.compile(
    r"\b(?:20\d{2}-\d{2}-\d{2}|today|tomorrow|this weekend|next week|this week|"
    r"in \d+ days?|(?:next )?(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday))\b", re.I)


def propose_commitments(text):
    """Conservative local suggestions, never authoritative promises or execution."""
    proposals = []
    # Keep phrases intact; split only sentences, lines and explicit semicolons.
    for part in re.split(r"(?<=[.!?])\s+|[\n;]+", text):
        part = part.strip()
        if not part or not _ACTION.search(part):
            continue
        kind = "waiting" if re.search(r"\bwaiting (for|on)\b", part, re.I) else (
            "follow_up" if re.search(r"\bfollow[ -]up\b", part, re.I) else "commitment")
        match = _TIMING.search(part)
        timing = match.group(0) if match else None
        try:
            parsed = parse_timing_phrase(timing)
            due = parsed.normalized_iso
        except (ValueError, OverflowError):
            due = None
        proposals.append({"title": part[:500], "context": "", "kind": kind,
                          "timing_text": timing, "due_on": due})
        if len(proposals) == 8:
            break
    return proposals


def commitment_briefing(question):
    """Answer a few explicit status requests from corrected, confirmed records."""
    from app import database as db
    from app.harness import record_version
    cleaned = question.lower().strip().rstrip("?.!")
    if cleaned not in {
        "what needs attention today", "what is due today", "what's due today",
        "what am i waiting for", "show my commitments", "what are my commitments",
        "what is overdue", "what's overdue",
    }:
        return None
    today = today_in_configured_tz().isoformat()
    items = [item for item in db.list_commitments() if item["status"] == "open"]
    if "waiting" in cleaned:
        items = [item for item in items if item["kind"] == "waiting"]
    elif "overdue" in cleaned:
        items = [item for item in items if item["due_on"] and item["due_on"] < today]
    elif "today" in cleaned:
        items = [item for item in items if item["due_on"] and item["due_on"] <= today]
    items.sort(key=lambda item: (item["due_on"] or "9999", item["id"]))
    if not items:
        return {"answer": "No confirmed commitments match that view. Suggestions still awaiting your review are in Today → To review.", "citations": []}
    explicit_list = cleaned in {'show my commitments', 'what are my commitments'}
    limit = 20 if explicit_list else 3
    lines, citations = [], []
    for item in items[:limit]:
        lines.append(item["title"].rstrip('.!?') + (f" ({item['due_on']})" if item["due_on"] else ' (no date saved)'))
        source_id = item["source_item_id"]
        citations.append({"id": f"commitment-{item['id']}", "commitment_id": item["id"],
                          "item_id": source_id, "title": item["title"], "excerpt": item["title"],
                          "record_type": "commitment", "record_id": item["id"],
                          "version": record_version("commitment", item)})
    if explicit_list:
        reply = 'Your confirmed commitments:\n' + '\n'.join('• ' + line for line in lines)
    else:
        reply = 'Your confirmed commitments are ' + '; '.join(lines) + '.'
    return {"answer": reply, "citations": citations}


@router.get("/messages")
def messages():
    from app import database as db
    return db.list_assistant_exchanges()


@router.get("/memory-quality")
def memory_quality(response: Response):
    from app.memory_quality import suggestions
    response.headers["Cache-Control"] = "no-store"
    return suggestions()


@router.get("/daily-review")
def daily_review(response: Response):
    from app.memory_quality import daily_review as review
    response.headers["Cache-Control"] = "no-store"
    return review()


@router.post("/messages")
def send_message(payload: AssistantMessageCreate, request: Request):
    from app import database as db
    from app import assistant_ai as ai
    from app.assistant_intelligence import interpret
    value = ai.credentials(request)
    if payload.commitment_id:
        target = db.get_commitment(payload.commitment_id)
        if target is None or target["status"] != "open":
            raise HTTPException(404, "Open commitment not found.")
    try:
        exchange, created = db.begin_assistant_exchange(payload.text, payload.intent, payload.request_key)
    except ValueError as exc:
        raise HTTPException(409, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception:
        logger.error('Assistant initial persistence failed; no personal content logged')
        raise HTTPException(500, 'Unable to confirm that your message was saved. Your text is still available; retry the same submission.') from None
    if not created:
        return exchange
    if exchange["source_item_id"]:
        from app.harness import verify_saved
        verify_saved(db.get_item_from_db, exchange["source_item_id"], {"raw_text": payload.text})
    if payload.intent == "capture" and payload.capture_category and exchange["source_item_id"]:
        db.set_note_category(exchange["source_item_id"], payload.capture_category)
    if payload.intent == "ask":
        try:
            briefing = commitment_briefing(payload.text)
            if briefing is not None:
                return _finish_exchange(exchange["id"], briefing["answer"],
                    "ask_commitments", citations=briefing["citations"])
            from app.retrieval.assistant_memory import answer as recall
            answer = recall(payload.text, value, db.list_assistant_exchanges()[:-1])
            return _finish_exchange(exchange["id"], answer["answer"],
                answer["mode"], citations=answer["citations"], meta=answer["meta"])
        except HTTPException:
            raise  # Persistence, verification and reset failures are not AI fallbacks.
        except Exception:
            logger.warning("Assistant recall failed; no provider or note content logged")
            return _finish_exchange(exchange["id"],
                "I couldn't search your memory just now. Please try your question again.", "ask_failed")
    try:
        proposals, reply, meta = interpret(payload.text, db.list_commitments(), value,
                                           payload.commitment_id, payload.intent)
        return _finish_exchange(exchange["id"], reply,
            payload.intent + ("_live" if meta["provider"] == "live" else "_local"), proposals, meta=meta)
    except HTTPException:
        raise
    except Exception:
        logger.warning("Assistant suggestions failed; original already saved")
        return _finish_exchange(exchange["id"],
            "Your message is saved. I couldn't suggest changes this time. No plan was changed.", payload.intent + "_failed")


@router.get("/commitments")
def commitments():
    from app import database as db
    from app.assistant_intelligence import briefing
    from app.memory_quality import daily_review
    items = db.list_commitments()
    return {"reference_date": today_in_configured_tz().isoformat(), "items": items,
            "briefing": briefing(items), "daily_review": daily_review(items)}


@router.get("/commitments/{commitment_id}")
def commitment(commitment_id: int):
    from app import database as db
    item = db.get_commitment(commitment_id)
    if item is None:
        raise HTTPException(404, "Commitment not found.")
    return item


@router.patch("/commitments/{commitment_id}")
def edit_commitment(commitment_id: int, payload: CommitmentUpdate):
    from app import database as db
    changes = payload.model_dump()
    changes["due_on"] = payload.due_on.isoformat() if payload.due_on else None
    try:
        result = db.update_commitment(commitment_id, changes)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if result is None:
        raise HTTPException(404, detail="Commitment not found.")
    from app.harness import verify_saved
    expected = {k: changes[k] for k in ("title", "context", "kind", "status", "due_on")}
    result["verification"] = verify_saved(db.get_commitment, result["id"], expected)
    if payload.dependency is not None and db.get_commitment(result["id"])["details"].get("dependency", "") != payload.dependency:
        raise HTTPException(500, "The saved dependency could not be verified. Refresh before retrying.")
    return result


@router.get("/commitments/{commitment_id}/draft")
def draft_follow_up(commitment_id: int):
    from app import database as db
    item = db.get_commitment(commitment_id)
    if item is None:
        raise HTTPException(404, detail="Commitment not found.")
    # An editable template, explicitly not a sent message or a claimed outcome.
    return {"text": "Hi, just following up on this:\n\n" + item["title"] +
            "\n\nCould you share an update when you have a moment? Thank you.",
            "source_item_id": item["source_item_id"], "sent": False, "mode": "template", "generated_at": utc_now_iso()}


@router.post("/commitments/{commitment_id}/draft")
def prepare_follow_up(commitment_id: int, payload: AssistantDraftRequest, request: Request):
    from app import assistant_ai as ai
    from app import database as db
    from app.retrieval.assistant_memory import retrieve
    item = db.get_commitment(commitment_id)
    if item is None:
        raise HTTPException(404, "Commitment not found.")
    result = draft_follow_up(commitment_id)
    value = ai.credentials(request)
    if value:
        try:
            evidence, info = retrieve(item["title"] + " " + item["context"], value)
            generated = ai.generate(value, ai.DraftResult,
                "Write an editable follow-up using only supplied facts and the current commitment. "
                "Current confirmed fields outrank historical captures. Do not promise a new delivery date or invent names. "
                "Respect the requested edit. This is a draft, never sent. Keep it under 200 words.",
                {"commitment": item, "evidence": evidence, "instruction": payload.instruction,
                 "preferred_writing_style": db.get_personal_preferences().get("writing_style", "plain"),
                 "previous_draft": payload.previous_draft})
            if not generated.text.strip() or len(generated.text) > 3000:
                raise ValueError("Unusable draft")
            result.update(text=generated.text, mode="live", meta=info, generated_at=utc_now_iso())
            return result
        except Exception as error:
            from app.harness import recovery
            result["recovery"] = recovery(error, "Editable local template; no live drafting.")
            result["notice"] = result["recovery"]["reason"] + " Showing an editable local template."
    if payload.previous_draft and "short" in payload.instruction.lower():
        result["text"] = "Hi, checking in on: " + item["title"] + ". Any update? Thanks."
    dependency = item["details"].get("dependency")
    if dependency and not payload.previous_draft:
        result["text"] = "Hi, checking in on " + dependency + ".\n\nThis will help me move forward with: " + item["title"] + ".\n\nThank you."
    return result
