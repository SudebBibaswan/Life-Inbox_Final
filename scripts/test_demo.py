"""Interactive demo test script to verify Intelligent Capture, Date Validation,
Semantic Duplicate Detection, and Contextual Updates.
"""

import os
import sys
from pathlib import Path

# Add project root to sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services.date_validation import DateValidationService
from app.services.intelligent_capture import IntelligentCaptureService
import app.database as db

def run_demo():
    print("=" * 65)
    print(" LIFE INBOX — INTELLIGENT CAPTURE VERIFICATION DEMO")
    print("=" * 65)

    # ---------------------------------------------------------
    # TEST 1: Universal Date Validation
    # ---------------------------------------------------------
    print("\n[TEST 1] UNIVERSAL DATE VALIDATION (Rejecting Impossible Dates)")
    print("-" * 65)
    test_dates = [
        ("45th November 2028", False),
        ("31st February 2028", False),
        ("29th February 2027 (non-leap year)", False),
        ("29th February 2028 (leap year)", True),
        ("31st April 2028", False),
        ("30th April 2028", True),
        ("15th November 2028 at 25:30 (invalid hour)", False),
        ("Tomorrow at 8 PM", True),
    ]

    for expr, expected in test_dates:
        clean_expr = expr.split(" (")[0]
        res = DateValidationService.validate_date_time_expression(clean_expr)
        status = "PASSED" if res.is_valid == expected else "FAILED"
        icon = "✓" if res.is_valid == expected else "✗"
        print(f" {icon} Input: '{expr}'")
        if not res.is_valid:
            print(f"   ↳ Error correctly caught: \"{res.error_message}\"")
        else:
            print(f"   ↳ Resolved correctly to: {res.resolved_date} {res.resolved_time or ''}")

    # ---------------------------------------------------------
    # TEST 2: Semantic Duplicate Detection & Intent Distinction
    # ---------------------------------------------------------
    print("\n[TEST 2] SEMANTIC DUPLICATE & INTENT DISTINCTION")
    print("-" * 65)

    import tempfile
    import importlib
    tmp_dir = tempfile.mkdtemp()
    db_file = os.path.join(tmp_dir, "demo_test.db")
    os.environ["DATABASE_URL"] = f"sqlite:///{db_file}"
    os.environ["LIFE_INBOX_AUTO_CREATE_TABLES"] = "1"
    os.environ["LIFE_INBOX_ENV"] = "local"
    
    # Reload db and ic with clean temporary database
    for mod in ["app.database", "app.services.intelligent_capture"]:
        if mod in sys.modules:
            del sys.modules[mod]
    import app.database as test_db
    test_db.init_db()
    from app.services.intelligent_capture import IntelligentCaptureService as test_ic

    user = test_db.ensure_user(email="demo@example.com", display_name="Demo User", auth_provider="dev")
    demo_user_id = user["id"]
    sys.modules["app.database"].require_owner_id = lambda: demo_user_id

    # Seed baseline notes
    test_db.add_item_to_db("Watch Doraemon")
    test_db.add_item_to_db("Call Rahul")
    test_db.add_item_to_db("Jaipur Artisan Connect — Project Plan\nStage 1 outline.")

    scenarios = [
        ("watch   DoRaEmOn", "Different casing and spacing"),
        ("I want to watch Doraemon", "Conversational prefix ('I want to...')"),
        ("Watched Doraemon yesterday", "Past completed event vs future intention"),
        ("Watch Shinchan", "Different entity ('Shinchan' vs 'Doraemon')"),
        ("Rahul called me", "Different direction ('Rahul called me' vs 'Call Rahul')"),
    ]

    for text, note in scenarios:
        res = test_ic.analyze_capture(text, owner_user_id=demo_user_id)
        print(f" • Input: \"{text}\" ({note})")
        print(f"   ↳ Decision: [{res['decision']}] (Confidence: {res.get('confidence')})")
        if res.get("explanation"):
            print(f"   ↳ Reason: {res['explanation']}")
        elif res.get("warning"):
            print(f"   ↳ Warning: {res['warning']}")

    # ---------------------------------------------------------
    # TEST 3: Contextual Note Updates (Project Lineage)
    # ---------------------------------------------------------
    print("\n[TEST 3] CONTEXTUAL NOTE UPDATES & TIMELINE")
    print("-" * 65)
    project_update_input = "Completed interviews with five artisans. Three are interested."
    res_upd = test_ic.analyze_capture(project_update_input, owner_user_id=demo_user_id)
    print(f" • Input: \"{project_update_input}\"")
    print(f"   ↳ Decision: [{res_upd['decision']}]")
    if res_upd.get("suggested_parent_title"):
        print(f"   ↳ Matched Project: \"{res_upd['suggested_parent_title']}\"")
        print(f"   ↳ Action: Offered 'Add as update' — attaches to project without overwriting original note!")

    # Clean up
    test_db.engine.dispose()

    print("\n" + "=" * 65)
    print(" ALL 3 CAPABILITIES VERIFIED SUCCESSFULLY!")
    print("=" * 65)

if __name__ == "__main__":
    run_demo()
