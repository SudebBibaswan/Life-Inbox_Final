"""Load a small, deterministic Ask demo for one existing Life Inbox account."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import database as db
from app.services.classification import VERSION, _updates, source
from app.services.extraction import heuristic_people, replace_mentions, resolve_entities


NOTES = [
    "I promised Rahul I would send him the project report by Friday.",
    "Rahul promised to send me the market research by Thursday.",
    "I am waiting for Ankit to share the financial model.",
    "Nisha said she and Dev discussed the product roadmap for EntropyAI.",
    "I decided to use subscription pricing because it creates predictable recurring revenue.",
    "The EntropyAI prototype is blocked because the testing dataset is incomplete.",
    "I completed the report and sent it to Rahul.",
]

TASKS = [
    ("Call Rahul about the report", "Medium", "tomorrow"),
    ("Review Rahul's market research", "High", "Thursday"),
    ("Find a testing dataset for EntropyAI", "High", None),
]


def index_item(item_id: int, owner_id: int) -> None:
    with db.SessionLocal() as session:
        item = db._owned_item(session, item_id, owner_id)
        text, version = source(item, _updates(session, item_id))
        extracted = heuristic_people(text)
        # The seed phrases use explicit, reviewed names so the demo index can be
        # queried immediately without waiting for Phi-3.
        for person in extracted.get("people", []):
            person["confidence"] = 0.96
        row = session.get(db.CaptureClassificationRecord, item_id)
        if row is None:
            row = db.CaptureClassificationRecord(item_id=item_id, owner_user_id=owner_id)
            session.add(row)
        row.source_version, row.classification_version, row.status = version, VERSION, "ready"
        row.extraction_version, row.extraction_status = 1, "uncertain"
        row.extraction_error_code, row.extraction_source_version = "demo_rules_people_only", version
        row.extraction_json = json.dumps(extracted)
        extracted = resolve_entities(session, extracted, owner_id)
        row.extraction_json = json.dumps(extracted)
        replace_mentions(session, item, extracted, version)
        session.commit()


def load(owner_id: int) -> dict:
    db.set_current_owner_id(owner_id)
    items = [db.add_item_to_db(text) for text in NOTES]
    for item in items:
        index_item(item["id"], owner_id)
    for number, (text, priority, timing) in enumerate(TASKS, start=1):
        db.create_task_from_chat(text=text, priority=priority, timing_text=timing,
                                 source_text=None, idempotency_key=f"compact-demo-{number}")
    return {"items": len(items), "tasks": len(TASKS)}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--owner-id", type=int, required=True)
    args = parser.parse_args()
    print(json.dumps(load(args.owner_id)))


if __name__ == "__main__":
    main()
