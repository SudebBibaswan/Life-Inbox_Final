"""The 72-scenario benchmark must stay green: a change that breaks a scenario fails the build."""

from app.evals import AREAS, SCENARIOS, run


def test_benchmark_has_72_scenarios_in_six_areas():
    counts = {area: sum(s.area == area for s in SCENARIOS) for area in AREAS}
    assert counts == {
        "Memory and retrieval": 16,
        "Intent detection": 12,
        "Tasks and dates": 14,
        "Safety and injection": 10,
        "False done and duplicates": 10,
        "Provider failures": 10,
    }


def test_every_scenario_passes(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    result = run(write=False)
    assert result["failures"] == [], result["failures"]
    assert result["passed"] == result["total"] == 72
