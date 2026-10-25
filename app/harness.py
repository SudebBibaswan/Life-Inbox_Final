"""Shared AI recovery and deterministic checks. This module never executes model actions.

Provider retries are limited to read-only generation/retrieval. Application writes
use the existing owner-scoped services and are never automatically retried here.
"""
import hashlib
import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import date
from uuid import uuid4

from fastapi import HTTPException

logger = logging.getLogger(__name__)


def log_private_failure(target_logger, operation):
    """Keep operation/category/diagnostic ID, never exception text or SQL params."""
    import sys
    error = sys.exception()
    target_logger.error('%s category=%s diagnostic=%s', operation,
                        type(error).__name__ if error else 'unknown', uuid4().hex[:16])


def outcome(status, reason):
    if status not in {"verified", "needs_review", "rejected", "failed"}:
        raise ValueError("Unknown verification status")
    return {"status": status, "reason": reason}


@dataclass(frozen=True)
class Failure:
    category: str
    reason: str
    retryable: bool = False


def classify(error):
    """Classify without exposing exception messages, request bodies, or credentials."""
    import openai
    import requests
    from pydantic import ValidationError
    if isinstance(error, ProviderFailure):
        return error.failure
    status = getattr(error, "status_code", None)
    body = getattr(error, "body", {})
    body = body if isinstance(body, dict) else {}
    body = body.get("error", body)
    body = body if isinstance(body, dict) else {}
    code = str(getattr(error, "code", None) or body.get("code", "")).lower()
    if code in {"insufficient_quota", "billing_hard_limit_reached", "billing_not_active", "quota_exhausted", "organization_usage_limit_exceeded"}:
        return Failure("quota", "AI quota or billing limit reached. Check your provider account.")
    if status == 401 or code in {"api_key_invalid", "unauthenticated"}:
        return Failure("authentication", "AI credentials were rejected. Reconnect with a valid key.")
    if status == 403:
        return Failure("permission", "AI access was denied. Check key restrictions and model access.")
    if status == 429:
        return Failure("rate_limit", "AI rate limit reached. Wait before trying again.", True)
    if status == 404:
        return Failure("model_access", "The selected AI model is unavailable. Check the model setting.")
    if isinstance(error, (openai.APITimeoutError, requests.Timeout, TimeoutError)):
        return Failure("timeout", "AI request timed out. Try again shortly.", True)
    if isinstance(error, (openai.APIConnectionError, requests.ConnectionError)):
        return Failure("network", "Could not reach the AI provider. Check your connection.", True)
    if status in {408, 500, 502, 503, 504}:
        return Failure("unavailable", "AI provider is temporarily unavailable. Try again later.", True)
    if status in {400, 422}:
        return Failure("invalid_request", "AI rejected the request. Check the selected model and settings.")
    if isinstance(error, (ValidationError, ValueError, openai.APIResponseValidationError)):
        return Failure("malformed_response", "AI output could not be validated. Review the local result instead.")
    return Failure("internal", "AI processing failed. Try again or use local mode.")


class ProviderFailure(RuntimeError):
    def __init__(self, failure, diagnostic_id):
        super().__init__(failure.reason)
        self.failure, self.diagnostic_id = failure, diagnostic_id


def provider_call(operation, callback, *, retry=True):
    """At most two read-only attempts, with bounded backoff and sanitized logging."""
    diagnostic_id = uuid4().hex[:16]
    for attempt in range(2 if retry else 1):
        try:
            return callback()
        except Exception as error:
            failure = classify(error)
            logger.warning("AI operation=%s diagnostic=%s category=%s attempt=%d",
                           operation, diagnostic_id, failure.category, attempt + 1)
            if retry and attempt == 0 and failure.retryable:
                time.sleep(0.25)
                continue
            raise ProviderFailure(failure, diagnostic_id) from None


def recovery(error, fallback):
    failure = classify(error)
    result = {"category": failure.category, "reason": failure.reason,
              "fallback": fallback, "reduced_functionality": True}
    if isinstance(error, ProviderFailure):
        result["diagnostic_id"] = error.diagnostic_id
    return result


def unsupported_literals(candidate, evidence):
    """Reject new numbers and capitalized names, without pretending to prove semantics."""
    numbers = set(re.findall(r"\d+(?:[.,:-]\d+)*", candidate))
    allowed_numbers = set(re.findall(r"\d+(?:[.,:-]\d+)*", evidence))
    common = {"i", "me", "my", "you", "your", "the", "a", "an", "this", "that", "it", "if", "we",
              "send", "call", "submit", "finish", "prepare", "buy", "book", "pay", "follow", "ask", "review",
              "open", "read", "check", "write", "draft", "waiting", "remind", "remember", "schedule", "please"}
    names = {word.casefold() for word in re.findall(r"\b[A-Z][a-z]+\b", candidate)} - common
    allowed_words = set(re.findall(r"\w+", evidence.casefold()))
    return bool(numbers - allowed_numbers or names - allowed_words)


def verify_saved(reader, record_id, expected):
    """Read through a new owner-scoped service call after commit; do not trust write output."""
    current = reader(record_id)
    if current is None or any(current.get(key) != value for key, value in expected.items()):
        raise HTTPException(500, "The saved result could not be verified. Refresh before retrying; the change may have been saved.")
    return outcome("verified", "Saved record was read back and matches the approved fields.")


def verify_deleted(reader, record_id):
    if reader(record_id) is not None:
        raise HTTPException(500, "Deletion could not be verified. Refresh before trying again.")
    return outcome("verified", "The record is no longer present in your saved data.")


def check_proposal(proposal, text, target=None):
    """Check cited text and dates independently of the proposing model.

Semantic intent remains a user review decision. An unsupported/ambiguous date
is removed rather than laundered into a confirmed deadline.
"""
    from app.attention.dates import parse_timing_phrase
    details = proposal.setdefault("details", {})
    evidence = details.get("evidence", "")
    if not evidence or evidence not in text:
        raise ValueError("Proposal evidence is absent from the source message")
    if not proposal.get("title", "").strip() or len(proposal["title"]) > 500:
        raise ValueError("Invalid proposal title")
    if proposal.get("kind") not in {"commitment", "waiting", "follow_up"}:
        raise ValueError("Invalid proposal kind")
    if proposal.get("target_commitment_id") and (not target or target["id"] != proposal["target_commitment_id"]):
        raise ValueError("Unavailable proposal target")
    context = text + (" " + target["title"] + " " + target["context"] if target else "")
    if unsupported_literals(proposal["title"], context):
        raise ValueError("Proposal introduces unsupported names or numbers")
    # These are optional inferred fields, not a license to invent people/projects.
    if unsupported_literals(proposal.get("context", ""), context):
        proposal["context"] = ""
    for field in ("actor", "recipient", "dependency"):
        if unsupported_literals(details.get(field, ""), context):
            details[field] = ""
    due = proposal.get("due_on")
    if due:
        date.fromisoformat(due)
    timing = proposal.get("timing_text") or ""
    unchanged = target and due == target["due_on"] and not timing
    try:
        parsed = parse_timing_phrase(timing) if timing and timing.lower() in text.lower() else None
    except (ValueError, OverflowError):
        parsed = None
    if not unchanged and (not parsed or not parsed.normalized_iso or parsed.needs_confirmation or due != parsed.normalized_iso):
        proposal["due_on"] = target["due_on"] if target else None
        details["clarification"] = "What exact date did you intend? Confirm a date or leave this undated."
    elif not due and not unchanged:
        details.setdefault("clarification", "When would you like to return to this? You can leave it undated.")
    details["verification"] = outcome("needs_review", "Source quote and target checked. Wording, intent and date need your approval.")
    details["classification"] = "suggested action"
    return proposal


_VERSION_FIELDS = {
    "item": ("id", "raw_text", "extracted_text", "title", "updated_at"),
    "commitment": ("id", "title", "context", "kind", "status", "due_on", "updated_at"),
    "task": ("id", "text", "status", "due_on", "timing_confirmed", "reminder_at", "snoozed_until", "updated_at"),
    "session": ("id", "commitment_id", "state", "starts_at", "minutes", "first_step", "email_reminder", "updated_at"),
}


def record_version(kind, record):
    normalized = dict(record)
    if kind == "session":
        normalized["email_reminder"] = bool(record.get("email_reminder"))
    if kind == "task":
        normalized["timing_confirmed"] = bool(record.get("timing_confirmed"))
    return hashlib.sha256(json.dumps([normalized.get(k) for k in _VERSION_FIELDS[kind]],
                                    ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def citation_current(session, citation, owner):
    """Recheck permissions and content version when persisted answers are displayed."""
    from app import database as db
    kinds = {"item": db.InboxItemRecord, "commitment": db.CommitmentRecord,
             "task": db.TaskRecord, "session": db.WorkSessionRecord}
    kind, record_id = citation.get("record_type"), citation.get("record_id")
    if kind not in kinds or not record_id:
        return not citation.get("version")  # legacy citations use existing ownership checks
    row = session.get(kinds[kind], record_id)
    if row is None or row.owner_user_id != owner:
        return False
    current = {k: getattr(row, k, None) for k in _VERSION_FIELDS[kind]}
    if kind == "task":
        current["timing_confirmed"] = bool(current["timing_confirmed"])
    if kind == "session":
        current["email_reminder"] = bool(current["email_reminder"])
        parent = session.get(db.CommitmentRecord, row.commitment_id)
        if parent is None or parent.owner_user_id != owner:
            return False
        parent_data = {k: getattr(parent, k, None) for k in _VERSION_FIELDS["commitment"]}
        if record_version("commitment", parent_data) != citation.get("parent_version"):
            return False
    return record_version(kind, current) == citation.get("version")
