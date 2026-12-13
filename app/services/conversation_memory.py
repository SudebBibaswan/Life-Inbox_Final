"""Bounded conversation memory with incremental structured + prose summarisation."""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.exc import OperationalError


def max_recent_turns() -> int:
    raw = (os.getenv("LIFE_INBOX_CONVERSATION_RECENT_TURNS") or "4").strip()
    try:
        return max(2, min(12, int(raw)))
    except ValueError:
        return 4


_PERSON_FILTER_RE = re.compile(r"\b(?:[Oo]nly|[Jj]ust|[Ww]ith|[Ff]rom|[Aa]bout|[Bb]y)\s+([A-Z][a-z]{2,24})\b")
_TIME_FILTER_RE = re.compile(
    r"\b(?:today|yesterday|last\s+week|this\s+week|last\s+month|this\s+month|recent)\b",
    re.IGNORECASE,
)
_DECISION_CUE_RE = re.compile(r"\b(?:decid(?:e|ed|ing)|decision|chose|picked|agreed|confirmed)\b", re.IGNORECASE)
_TASK_DONE_CUE_RE = re.compile(r"\b(?:completed|done|finished|closed|cancelled|dropped)\b", re.IGNORECASE)


def _extract_turn_signals(turns: list[dict[str, Any]], prior_state: dict[str, Any]) -> dict[str, Any]:
    """Incrementally merge entities, filters, decisions, resolved items, and citations from older turns."""
    people: list[str] = list(prior_state.get("active_people") or [])
    filters: dict[str, Any] = dict(prior_state.get("active_filters") or {})
    decisions: list[str] = list(prior_state.get("decisions") or [])
    resolved: list[str] = list(prior_state.get("resolved_items") or [])
    cited_ids: list[int] = list(prior_state.get("cited_item_ids") or [])

    def _add_unique(lst: list[str], value: str, cap: int = 8) -> None:
        cleaned = " ".join((value or "").split()).strip()
        if cleaned and cleaned not in lst:
            lst.append(cleaned)
        if len(lst) > cap:
            del lst[: len(lst) - cap]

    for msg in turns:
        text = str(msg.get("text") or "").strip()
        if not text:
            continue
        for match in _PERSON_FILTER_RE.findall(text):
            if match.lower() not in {"only", "just", "with", "from", "about", "last", "this", "today"}:
                _add_unique(people, match, cap=8)
                if re.search(rf"\b(?:only|just)\s+{re.escape(match)}\b", text, re.IGNORECASE):
                    filters["person"] = match

        t_match = _TIME_FILTER_RE.search(text)
        if t_match:
            filters["time_window"] = t_match.group(0).lower()

        if _DECISION_CUE_RE.search(text):
            _add_unique(decisions, text[:160], cap=5)
        if _TASK_DONE_CUE_RE.search(text):
            _add_unique(resolved, text[:140], cap=5)

        data = msg.get("data")
        if isinstance(data, dict):
            answer_obj = data.get("answer") if isinstance(data.get("answer"), dict) else data
            for citation in (answer_obj.get("citations") or []):
                if isinstance(citation, dict) and citation.get("item_id") is not None:
                    try:
                        cid = int(citation["item_id"])
                        if cid not in cited_ids:
                            cited_ids.append(cid)
                    except (TypeError, ValueError):
                        pass
        cited_ids = cited_ids[-12:]

    return {
        "active_people": people,
        "active_filters": filters,
        "decisions": decisions,
        "resolved_items": resolved,
        "cited_item_ids": cited_ids,
    }


def _compose_summary_text(older_turns: list[dict[str, Any]], state: dict[str, Any], prior_summary: str) -> str:
    """Build compact, deterministic, grounded conversation memory text (< ~180 words)."""
    parts: list[str] = []
    if prior_summary:
        # Keep prior summary concise before appending new developments.
        prior_lines = [line.strip() for line in prior_summary.splitlines() if line.strip()]
        if prior_lines:
            parts.extend(prior_lines[:3])

    user_topics = [
        " ".join(str(m.get("text") or "").split())[:110]
        for m in older_turns
        if m.get("role") == "user" and str(m.get("text") or "").strip()
    ]
    if user_topics:
        parts.append("Earlier questions: " + " | ".join(user_topics[-3:]))

    if state.get("active_people"):
        parts.append("Active people: " + ", ".join(state["active_people"]))
    if state.get("active_filters"):
        filt = ", ".join(f"{k}={v}" for k, v in state["active_filters"].items())
        parts.append(f"Active filters: {filt}")
    if state.get("decisions"):
        parts.append("Prior decisions/notes discussed: " + "; ".join(state["decisions"][-2:]))
    if state.get("resolved_items"):
        parts.append("Resolved/completed updates: " + "; ".join(state["resolved_items"][-2:]))
    if state.get("cited_item_ids"):
        parts.append("Previously cited item IDs: " + ", ".join(str(i) for i in state["cited_item_ids"][-6:]))

    combined = "\n".join(dict.fromkeys(parts))
    words = combined.split()
    if len(words) > 165:
        combined = " ".join(words[-165:])
    return combined


class ConversationMemoryService:
    """Persist and retrieve bounded recent turns + incremental conversation summary."""

    @staticmethod
    def build_context(
        *,
        owner_user_id: int,
        chat_id: Optional[int] = None,
        history: Optional[list[dict[str, Any]]] = None,
        recent_limit: Optional[int] = None,
    ) -> dict[str, Any]:
        """Return bounded recent turns plus incremental summary & active continuity state."""
        import app.database as db

        keep_n = recent_limit if recent_limit is not None else max_recent_turns()
        messages: list[dict[str, Any]] = []
        prior_summary = ""
        prior_state: dict[str, Any] = {}
        summarized_up_to = 0

        if chat_id is not None:
            try:
                with db.SessionLocal() as session:
                    chat = session.get(db.ChatRecord, int(chat_id))
                    if chat is None or chat.owner_user_id != owner_user_id:
                        chat = None
                    if chat is not None:
                        rows = session.scalars(
                            select(db.ChatMessageRecord)
                            .where(db.ChatMessageRecord.chat_id == chat.id)
                            .order_by(db.ChatMessageRecord.id.asc())
                        ).all()
                        messages = [
                            {
                                "id": int(r.id),
                                "role": r.role,
                                "text": r.text,
                                "data": json.loads(r.data_json) if r.data_json else None,
                                "created_at": r.created_at,
                            }
                            for r in rows
                        ]
                        existing_sum = session.scalar(
                            select(db.ChatSummaryRecord).where(
                                db.ChatSummaryRecord.chat_id == chat.id,
                                db.ChatSummaryRecord.owner_user_id == owner_user_id,
                            )
                        )
                        if existing_sum is not None:
                            summarized_up_to = int(existing_sum.summarized_up_to_msg_id or 0)
                            prior_summary = existing_sum.summary_text or ""
                            try:
                                prior_state = json.loads(existing_sum.structured_state_json or "{}")
                            except json.JSONDecodeError:
                                prior_state = {}
            except OperationalError:
                messages = []

        if not messages and history:
            messages = [
                {
                    "id": idx + 1,
                    "role": str(item.get("role") or "user"),
                    "text": str(item.get("text") or ""),
                    "data": item.get("data"),
                }
                for idx, item in enumerate(history)
                if isinstance(item, dict) and str(item.get("text") or "").strip()
            ]

        if not messages:
            return {
                "summary_text": "",
                "structured_state": {},
                "recent_turns": [],
                "total_turns": 0,
                "summarized_turns": 0,
                "context_fingerprint": "",
            }

        recent_turns = messages[-keep_n:]
        older_turns = messages[:-keep_n] if len(messages) > keep_n else []

        new_older = [m for m in older_turns if int(m.get("id") or 0) > summarized_up_to]
        state = dict(prior_state)
        summary_text = prior_summary

        if new_older:
            state = _extract_turn_signals(new_older, state)
            summary_text = _compose_summary_text(new_older, state, prior_summary)
            new_cutoff = max(int(m.get("id") or 0) for m in older_turns)
            if chat_id is not None:
                ConversationMemoryService._save_summary(
                    owner_user_id=owner_user_id,
                    chat_id=int(chat_id),
                    summarized_up_to_msg_id=new_cutoff,
                    summary_text=summary_text,
                    structured_state=state,
                    turn_count=len(older_turns),
                )
        elif not state and recent_turns:
            # Extract lightweight continuity cues from recent turns without persisting summary yet.
            state = _extract_turn_signals(recent_turns, {})

        # Secondary guardrail note: conversation summary aids continuity only, never replaces notes.
        guarded_summary = ""
        if summary_text:
            guarded_summary = (
                "CONVERSATION_MEMORY (continuity only; verify facts against primary evidence):\n"
                + summary_text
            )

        fp_payload = json.dumps(
            {
                "sum": summary_text,
                "recent": [(t.get("role"), t.get("text")) for t in recent_turns],
            },
            sort_keys=True,
            ensure_ascii=False,
        )
        fingerprint = hashlib.sha256(fp_payload.encode("utf-8")).hexdigest()[:16]

        return {
            "summary_text": guarded_summary,
            "raw_summary": summary_text,
            "structured_state": state,
            "recent_turns": [
                {"role": t["role"], "text": str(t["text"])[:400]}
                for t in recent_turns
            ],
            "total_turns": len(messages),
            "summarized_turns": len(older_turns),
            "context_fingerprint": fingerprint,
        }

    @staticmethod
    def _save_summary(
        *,
        owner_user_id: int,
        chat_id: int,
        summarized_up_to_msg_id: int,
        summary_text: str,
        structured_state: dict[str, Any],
        turn_count: int,
    ) -> None:
        import app.database as db

        now_iso = datetime.now(timezone.utc).isoformat()
        state_json = json.dumps(structured_state, ensure_ascii=False)
        src_ver = f"msg:{summarized_up_to_msg_id}"
        try:
            with db.SessionLocal() as session:
                chat = session.get(db.ChatRecord, chat_id)
                if chat is None or chat.owner_user_id != owner_user_id:
                    return
                row = session.scalar(
                    select(db.ChatSummaryRecord).where(
                        db.ChatSummaryRecord.chat_id == chat_id,
                        db.ChatSummaryRecord.owner_user_id == owner_user_id,
                    )
                )
                if row is None:
                    row = db.ChatSummaryRecord(
                        chat_id=chat_id,
                        owner_user_id=owner_user_id,
                        summarized_up_to_msg_id=summarized_up_to_msg_id,
                        summary_text=summary_text,
                        structured_state_json=state_json,
                        turn_count=turn_count,
                        source_version=src_ver,
                        created_at=now_iso,
                        updated_at=now_iso,
                    )
                    session.add(row)
                else:
                    row.summarized_up_to_msg_id = summarized_up_to_msg_id
                    row.summary_text = summary_text
                    row.structured_state_json = state_json
                    row.turn_count = turn_count
                    row.source_version = src_ver
                    row.updated_at = now_iso
                session.commit()
        except OperationalError:
            pass
