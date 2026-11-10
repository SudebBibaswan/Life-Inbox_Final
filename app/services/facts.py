"""Evidence-Based Memory Guardrail (Guardrail 2).

Maintains a traceable evidence model for personal facts extracted from inbox items.
Distinguishes explicit, inferred, user-confirmed, contradicted, and outdated facts.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional


def _session():
    import app.database as database
    return database.SessionLocal()


class PersonalFactService:
    STATUS_EXPLICIT = "explicit"
    STATUS_INFERRED = "inferred"
    STATUS_CONFIRMED = "user_confirmed"
    STATUS_CONTRADICTED = "contradicted"
    STATUS_OUTDATED = "outdated"

    @classmethod
    def record_fact(
        cls,
        *,
        owner_user_id: int,
        source_item_id: int,
        fact_key: str,
        fact_value: str,
        source_excerpt: Optional[str] = None,
        source_version: int = 1,
        confidence: str = "medium",
        verification_status: str = STATUS_INFERRED,
    ) -> Dict[str, Any]:
        """Record or update a personal fact with traceable source evidence."""
        from sqlalchemy import select
        import app.database as database

        now = datetime.now(timezone.utc).isoformat()
        clean_key = fact_key.strip().lower()
        clean_val = fact_value.strip()

        with _session() as session:
            # Check for existing facts with the same key for this owner
            existing_facts = session.scalars(
                select(database.PersonalFactRecord).where(
                    database.PersonalFactRecord.owner_user_id == owner_user_id,
                    database.PersonalFactRecord.fact_key == clean_key,
                )
            ).all()

            # Check if this exact source already recorded this fact
            for ef in existing_facts:
                if ef.source_item_id == source_item_id and ef.fact_key == clean_key:
                    ef.fact_value = clean_val
                    ef.source_excerpt = source_excerpt
                    ef.source_version = source_version
                    ef.confidence = confidence
                    ef.verification_status = verification_status
                    ef.updated_at = now
                    session.commit()
                    return cls._to_dict(ef)

            # Check for contradictions across different sources
            final_status = verification_status
            for ef in existing_facts:
                if ef.fact_value.lower() != clean_val.lower() and ef.verification_status != cls.STATUS_OUTDATED:
                    if ef.verification_status == cls.STATUS_CONFIRMED:
                        # User confirmed fact outranks AI-inferred fact
                        final_status = cls.STATUS_CONTRADICTED
                    else:
                        # Both are conflicting; mark existing as contradicted
                        ef.verification_status = cls.STATUS_CONTRADICTED
                        ef.updated_at = now
                        final_status = cls.STATUS_CONTRADICTED

            new_record = database.PersonalFactRecord(
                owner_user_id=owner_user_id,
                source_item_id=source_item_id,
                fact_key=clean_key,
                fact_value=clean_val,
                source_excerpt=source_excerpt,
                source_version=source_version,
                confidence=confidence,
                verification_status=final_status,
                extracted_at=now,
                updated_at=now,
            )
            session.add(new_record)
            session.commit()
            return cls._to_dict(new_record)

    @classmethod
    def list_facts(
        cls,
        owner_user_id: int,
        *,
        fact_key: Optional[str] = None,
        source_item_id: Optional[int] = None,
        include_outdated: bool = False,
    ) -> List[Dict[str, Any]]:
        """List personal facts for an owner, with optional filters."""
        from sqlalchemy import select
        import app.database as database

        with _session() as session:
            query = select(database.PersonalFactRecord).where(
                database.PersonalFactRecord.owner_user_id == owner_user_id
            )
            if fact_key:
                query = query.where(database.PersonalFactRecord.fact_key == fact_key.strip().lower())
            if source_item_id is not None:
                query = query.where(database.PersonalFactRecord.source_item_id == source_item_id)
            if not include_outdated:
                query = query.where(database.PersonalFactRecord.verification_status != cls.STATUS_OUTDATED)

            records = session.scalars(query.order_by(database.PersonalFactRecord.id.desc())).all()
            return [cls._to_dict(r) for r in records]

    @classmethod
    def confirm_fact(cls, owner_user_id: int, fact_id: int) -> Optional[Dict[str, Any]]:
        """Mark a fact as user-confirmed."""
        import app.database as database

        with _session() as session:
            record = session.get(database.PersonalFactRecord, fact_id)
            if record is None or record.owner_user_id != owner_user_id:
                return None
            record.verification_status = cls.STATUS_CONFIRMED
            record.updated_at = datetime.now(timezone.utc).isoformat()
            session.commit()
            return cls._to_dict(record)

    @classmethod
    def invalidate_facts_for_source(cls, source_item_id: int, mark_as: str = "outdated") -> int:
        """Mark facts dependent on an updated source item as outdated."""
        from sqlalchemy import select
        import app.database as database

        with _session() as session:
            facts = session.scalars(
                select(database.PersonalFactRecord).where(
                    database.PersonalFactRecord.source_item_id == source_item_id
                )
            ).all()
            now = datetime.now(timezone.utc).isoformat()
            count = len(facts)
            for fact in facts:
                fact.verification_status = mark_as
                fact.updated_at = now
            session.commit()
            return count

    @classmethod
    def _to_dict(cls, record) -> Dict[str, Any]:
        return {
            "id": record.id,
            "owner_user_id": record.owner_user_id,
            "source_item_id": record.source_item_id,
            "fact_key": record.fact_key,
            "fact_value": record.fact_value,
            "source_excerpt": record.source_excerpt,
            "source_version": record.source_version,
            "confidence": record.confidence,
            "verification_status": record.verification_status,
            "extracted_at": record.extracted_at,
            "updated_at": record.updated_at,
        }
