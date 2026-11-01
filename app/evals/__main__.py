"""python -m app.evals  — run the 72-scenario benchmark and print a table."""

import sys

from app.evals import RESULTS_PATH, run

result = run()
width = max(len(a["area"]) for a in result["areas"])
for a in result["areas"]:
    change = a.get("change")
    note = "" if change in (None, 0) else f"  ({change:+d})"
    print(f"{a['area']:<{width}}  {a['passed']:>2}/{a['scenarios']:<2}  {a['pass_pct']:>3}%{note}")
print(f"{'Total':<{width}}  {result['passed']:>2}/{result['total']}")
for f in result["failures"]:
    print(f"  FAIL  [{f['area']}] {f['name']}  {f['error'] or ''}")
print(f"Saved to {RESULTS_PATH}")
sys.exit(0 if result["passed"] == result["total"] else 1)
