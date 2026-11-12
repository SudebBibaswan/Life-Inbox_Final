"""Persistent owner-scoped AI response cache with deterministic invalidation."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import event, func, or_, select, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session


DEFAULT_FEATURE_TTLS: dict[str, int] = {
    "capture_classification": 7 * 24 * 3600,
    "capture_extraction": 7 * 24 * 3600,
    "capture_similarity": 24 * 3600,
    "ask_synthesis": 4 * 3600,
    "memory_answer": 4 * 3600,
    "intent_classify": 12 * 3600,
    "organize": 12 * 3600,
    "topic_suggest": 24 * 3600,
    "summary": 24 * 3600,
    "conversation_summary": 7 * 24 * 3600,
    "image_describe": 7 * 24 * 3600,
    "first_step": 12 * 3600,
}

# Features whose outputs depend on the owner's wider library/task/relationship state.
LIBRARY_DEPENDENT_FEATURES = (
    "ask_synthesis",
    "ask_deterministic",
    "memory_answer",
    "intent_classify",
    "organize",
    "topic_suggest",
    "capture_similarity",
    "summary",
)

_HOOKS_INSTALLED = False


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now_utc().isoformat()


def normalize_cache_text(text: Optional[str]) -> str:
    return " ".join((text or "").split()).strip().lower()


def compute_cache_key(
    *,
    owner_user_id: int,
    feature: str,
    input_payload: Any,
    model_name: str,
    prompt_version: str,
    source_version: str = "",
    filter_key: str = "",
) -> str:
    """Compute a deterministic SHA-256 key binding owner, feature, content, model, prompt, version, and filters."""
    canonical = json.dumps(
        {
            "owner": int(owner_user_id),
            "feature": feature,
            "input": input_payload,
            "model": model_name or "local",
            "prompt": prompt_version or "v1",
            "source_version": str(source_version or ""),
            "filter": str(filter_key or ""),
        },
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def library_state_version(owner_user_id: int) -> str:
    """Fast owner-scoped library fingerprint used so stale Ask/Organize caches never leak."""
    import app.database as db

    try:
        with db.SessionLocal() as session:
            item_stats = session.execute(
                select(
                    func.count(db.InboxItemRecord.id),
                    func.max(db.InboxItemRecord.updated_at),
                    func.max(db.InboxItemRecord.id),
                ).where(db.InboxItemRecord.owner_user_id == owner_user_id)
            ).one()
            upd_stats = session.execute(
                select(
                    func.count(db.ItemUpdateRecord.id),
                    func.max(db.ItemUpdateRecord.updated_at),
                ).where(db.ItemUpdateRecord.owner_user_id == owner_user_id)
            ).one()
            task_stats = session.execute(
                select(
                    func.count(db.TaskRecord.id),
                    func.max(db.TaskRecord.updated_at),
                ).where(db.TaskRecord.owner_user_id == owner_user_id)
            ).one()
            rel_stats = session.execute(
                select(
                    func.count(db.RelationshipRecord.id),
                    func.max(db.RelationshipRecord.updated_at),
                ).where(db.RelationshipRecord.owner_user_id == owner_user_id)
            ).one()
            raw = (
                f"i:{item_stats[0]}:{item_stats[1]}:{item_stats[2]}|"
                f"u:{upd_stats[0]}:{upd_stats[1]}|"
                f"t:{task_stats[0]}:{task_stats[1]}|"
                f"r:{rel_stats[0]}:{rel_stats[1]}"
            )
            return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
    except Exception:
        return "unknown"


class AICacheService:
    """Owner-isolated persistent cache for structured AI outputs and Ask syntheses."""

    @staticmethod
    def get(
        *,
        owner_user_id: int,
        feature: str,
        cache_key: str,
        source_version: Optional[str] = None,
        model_name: Optional[str] = None,
        prompt_version: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        import app.database as db

        now_iso = _now_iso()
        try:
            with db.SessionLocal() as session:
                row = session.scalar(
                    select(db.AiCacheRecord)
                    .where(
                        db.AiCacheRecord.owner_user_id == owner_user_id,
                        db.AiCacheRecord.feature == feature,
                        db.AiCacheRecord.cache_key == cache_key,
                        db.AiCacheRecord.invalidated_at.is_(None),
                        or_(
                            db.AiCacheRecord.expires_at.is_(None),
                            db.AiCacheRecord.expires_at > now_iso,
                        ),
                    )
                    .limit(1)
                )
                if row is None:
                    return None
                if source_version is not None and (row.source_version or "") != str(source_version or ""):
                    return None
                if model_name is not None and row.model_name != model_name:
                    return None
                if prompt_version is not None and row.prompt_version != prompt_version:
                    return None
                payload = json.loads(row.response_json)
                row.hit_count = int(row.hit_count or 0) + 1
                row.last_hit_at = now_iso
                session.commit()
                return {
                    "payload": payload,
                    "hit_count": row.hit_count,
                    "source_version": row.source_version,
                    "model_name": row.model_name,
                    "prompt_version": row.prompt_version,
                    "created_at": row.created_at,
                }
        except OperationalError:
            return None
        except Exception:
            return None

    @staticmethod
    def put(
        *,
        owner_user_id: int,
        feature: str,
        cache_key: str,
        response_payload: Any,
        model_name: str,
        prompt_version: str,
        source_version: str = "",
        request_type: str = "",
        ttl_seconds: Optional[int] = None,
    ) -> bool:
        import app.database as db

        ttl = int(ttl_seconds if ttl_seconds is not None else DEFAULT_FEATURE_TTLS.get(feature, 24 * 3600))
        now = _now_utc()
        now_iso = now.isoformat()
        expires_iso = (now + timedelta(seconds=max(1, ttl))).isoformat()
        serialized = json.dumps(response_payload, ensure_ascii=False, default=str)

        try:
            with db.SessionLocal() as session:
                existing = session.scalar(
                    select(db.AiCacheRecord).where(
                        db.AiCacheRecord.owner_user_id == owner_user_id,
                        db.AiCacheRecord.feature == feature,
                        db.AiCacheRecord.cache_key == cache_key,
                    )
                )
                if existing is not None:
                    existing.source_version = str(source_version or "")
                    existing.model_name = model_name or "local"
                    existing.prompt_version = prompt_version or "v1"
                    existing.request_type = request_type or None
                    existing.response_json = serialized
                    existing.ttl_seconds = ttl
                    existing.expires_at = expires_iso
                    existing.invalidated_at = None
                    existing.created_at = now_iso
                    session.commit()
                    return True

                session.add(
                    db.AiCacheRecord(
                        owner_user_id=owner_user_id,
                        feature=feature,
                        cache_key=cache_key,
                        source_version=str(source_version or ""),
                        model_name=model_name or "local",
                        prompt_version=prompt_version or "v1",
                        request_type=request_type or None,
                        response_json=serialized,
                        hit_count=0,
                        ttl_seconds=ttl,
                        expires_at=expires_iso,
                        created_at=now_iso,
                        last_hit_at=None,
                        invalidated_at=None,
                    )
                )
                try:
                    session.commit()
                    return True
                except IntegrityError:
                    session.rollback()
                    # Concurrent insert: overwrite cleanly.
                    existing = session.scalar(
                        select(db.AiCacheRecord).where(
                            db.AiCacheRecord.owner_user_id == owner_user_id,
                            db.AiCacheRecord.feature == feature,
                            db.AiCacheRecord.cache_key == cache_key,
                        )
                    )
                    if existing is None:
                        return False
                    existing.source_version = str(source_version or "")
                    existing.model_name = model_name or "local"
                    existing.prompt_version = prompt_version or "v1"
                    existing.request_type = request_type or None
                    existing.response_json = serialized
                    existing.ttl_seconds = ttl
                    existing.expires_at = expires_iso
                    existing.invalidated_at = None
                    existing.created_at = now_iso
                    session.commit()
                    return True
        except OperationalError:
            return False
        except Exception:
            return False

    @staticmethod
    def invalidate_owner(
        owner_user_id: int,
        *,
        features: Optional[tuple[str, ...]] = None,
        session: Optional[Session] = None,
    ) -> int:
        import app.database as db

        now_iso = _now_iso()
        stmt = (
            update(db.AiCacheRecord)
            .where(
                db.AiCacheRecord.owner_user_id == owner_user_id,
                db.AiCacheRecord.invalidated_at.is_(None),
            )
            .values(invalidated_at=now_iso)
        )
        if features:
            stmt = stmt.where(db.AiCacheRecord.feature.in_(list(features)))

        if session is not None:
            try:
                res = session.execute(stmt)
                return int(res.rowcount or 0)
            except OperationalError:
                return 0

        try:
            with db.SessionLocal() as s:
                res = s.execute(stmt)
                s.commit()
                return int(res.rowcount or 0)
        except OperationalError:
            return 0

    @staticmethod
    def stats(owner_user_id: Optional[int] = None) -> dict[str, Any]:
        import app.database as db

        now_iso = _now_iso()
        try:
            with db.SessionLocal() as session:
                base = select(db.AiCacheRecord)
                if owner_user_id is not None:
                    base = base.where(db.AiCacheRecord.owner_user_id == owner_user_id)
                rows = session.scalars(base).all()
                active = [
                    r
                    for r in rows
                    if r.invalidated_at is None and (r.expires_at is None or r.expires_at > now_iso)
                ]
                return {
                    "entries_total": len(rows),
                    "entries_active": len(active),
                    "entries_invalidated": sum(1 for r in rows if r.invalidated_at is not None),
                    "stored_cache_hits": sum(int(r.hit_count or 0) for r in rows),
                }
        except OperationalError:
            return {
                "entries_total": 0,
                "entries_active": 0,
                "entries_invalidated": 0,
                "stored_cache_hits": 0,
            }


def _record_invalidation_targets(session: Session, db) -> None:
    domain_classes = (
        db.InboxItemRecord,
        db.ItemUpdateRecord,
        db.ItemVersionRecord,
        db.TaskRecord,
        db.TopicRecord,
        db.ItemInsightRecord,
        db.ItemRelationRecord,
        db.CaptureClassificationRecord,
        db.ExtractedMentionRecord,
        db.EntityNodeRecord,
        db.RelationshipRecord,
        db.PersonalFactRecord,
    )
    item_scoped_classes = (
        db.InboxItemRecord,
        db.ItemUpdateRecord,
        db.ItemVersionRecord,
        db.CaptureClassificationRecord,
        db.ExtractedMentionRecord,
        db.PersonalFactRecord,
    )

    pending: dict[int, set[str]] = session.info.setdefault("_ai_cache_pending_invalidations", {})
    for obj in tuple(session.new) + tuple(session.dirty) + tuple(session.deleted):
        if not isinstance(obj, domain_classes):
            continue
        owner_id = getattr(obj, "owner_user_id", None)
        if owner_id is None:
            continue
        owner_key = int(owner_id)
        feats = pending.setdefault(owner_key, set())
        feats.update(LIBRARY_DEPENDENT_FEATURES)
        if isinstance(obj, item_scoped_classes):
            feats.update(("capture_classification", "capture_extraction", "image_describe"))


def install_cache_invalidation_hooks() -> None:
    """Install global ORM session listeners to invalidate owner caches atomically on mutations."""
    global _HOOKS_INSTALLED
    if _HOOKS_INSTALLED:
        return
    _HOOKS_INSTALLED = True

    @event.listens_for(Session, "after_flush")
    def _capture_domain_mutations(session: Session, flush_context) -> None:
        if session.info.get("_skip_ai_cache_invalidation"):
            return
        import app.database as db

        _record_invalidation_targets(session, db)

    @event.listens_for(Session, "before_commit")
    def _flush_cache_invalidations(session: Session) -> None:
        pending: Optional[dict[int, set[str]]] = session.info.pop("_ai_cache_pending_invalidations", None)
        if not pending or session.info.get("_skip_ai_cache_invalidation"):
            return
        import app.database as db

        now_iso = _now_iso()
        session.info["_skip_ai_cache_invalidation"] = True
        try:
            for owner_id, features in pending.items():
                if not features:
                    continue
                try:
                    session.execute(
                        update(db.AiCacheRecord)
                        .where(
                            db.AiCacheRecord.owner_user_id == owner_id,
                            db.AiCacheRecord.invalidated_at.is_(None),
                            db.AiCacheRecord.feature.in_(sorted(features)),
                        )
                        .values(invalidated_at=now_iso)
                    )
                except OperationalError:
                    # Synthetic unit test DBs without ai_cache must still commit cleanly.
                    pass
        finally:
            session.info["_skip_ai_cache_invalidation"] = False
