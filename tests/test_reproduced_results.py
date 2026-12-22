"""Verify the published experiments and their regenerated tables."""
import json
from collections import Counter
from pathlib import Path

import pytest

from scripts import report_tables
from scripts.part1_recovery import SCENARIOS, summarize

RESULTS = Path(__file__).resolve().parents[1] / "report" / "results" / "reproduced"


def read(name):
    return json.loads((RESULTS / name).read_text())


def test_recovery_results_and_publication_invariants():
    data = read("part1.json")
    assert data["env"]["HARNESS_LLM"] == "sim"
    rows = data["runs"]
    assert Counter(row["scenario"] for row in rows) == {s: 5 for s in SCENARIOS}
    assert summarize(rows) == data["summary"]
    for row in rows:
        expected = SCENARIOS[row["scenario"]].get("expect", "SUCCEEDED")
        assert row["status"] == expected
        assert row["logical_publications"] == (1 if expected == "SUCCEEDED" else 0)
        assert row["duplicate_logical_publications"] == 0
    assert data["pubsvc_stats"]["logical_publications"] == 40
    assert data["pubsvc_stats"]["publish_requests"] == 50
    assert data["pubsvc_stats"]["duplicate_logical_publications"] == 0


def test_lifecycle_results_and_terminal_invariants():
    data = read("part2.json")
    assert data["env"]["HARNESS_LLM"] == "sim"
    r = data["results"]
    assert r["1_approval_on_time"]["succeeded"] == r["1_approval_on_time"]["jobs"] == 30
    assert r["2_approval_missing_times_out"]["statuses"] == ["TIMED_OUT"]
    assert r["3_duplicate_delivery"]["reported_duplicate"] == 40
    assert r["4_late_events"]["after_cancel"]["final_statuses"] == ["CANCELLED"]
    assert r["4_late_events"]["after_timeout"]["final_statuses"] == ["TIMED_OUT"]
    assert sum(v["trials"] for v in r["5_races"].values()) == 75
    assert r["6_restart_while_waiting"]["wait_state_deadline_and_approval_id_preserved"] == 5
    assert r["6_restart_while_waiting"]["expired_during_downtime"]["timed_out_after_restart_s"] < 0
    g = r["global"]
    assert sum(g["jobs_by_status"].values()) == g["jobs"] == 177
    for key in ("invalid_transitions", "transitions_out_of_terminal_state",
                "jobs_with_more_than_one_terminal_transition", "step_results_committed_after_terminal",
                "duplicate_logical_publications"):
        assert g[key] == 0
    assert g["succeeded_jobs"] == g["logical_publications"] == 45
    assert g["publication_for_every_succeeded_job"]


def test_real_model_results_and_recovery():
    d = read("real_llm.json")
    assert d["env"]["HARNESS_LLM"] == "anthropic"
    assert d["model"] == d["env"]["HARNESS_LLM_MODEL"] == "claude-opus-5-5"
    normal, crash = d["runs"]["normal"], d["runs"]["crash_during_draft"]
    for run in (normal, crash):
        assert run["status"] == "SUCCEEDED"
        assert len(run["steps"]) == 11
        assert run["publication_id"]
        assert run["cost_usd"] == pytest.approx(sum(c["cost_usd"] for c in run["calls"]), abs=1e-5)
        assert run["input_tokens"] == sum(c["input_tokens"] for c in run["calls"])
        assert run["output_tokens"] == sum(c["output_tokens"] for c in run["calls"])
    assert normal["llm_calls_not_committed"] == 0
    assert crash["llm_calls_not_committed"] == 1
    assert "003-draft#1:lost" in crash["attempts"]
    assert "003-draft#2:ok" in crash["attempts"]
    assert normal["publication_id"] != crash["publication_id"]
    assert d["pubsvc"]["logical_publications"] == 2
    assert d["pubsvc"]["duplicate_logical_publications"] == 0


def test_reproduced_manifest_and_tables(monkeypatch):
    docs = [read(name) for name in ("part1.json", "part2.json", "real_llm.json")]
    for field in ("revision", "os", "machine", "cpu_count", "python", "sqlite", "packages"):
        assert all(d["environment"][field] == docs[0]["environment"][field] for d in docs)
    monkeypatch.setattr(report_tables, "R", str(RESULTS))
    for fn, name in ((report_tables.part1, "part1_tables.md"),
                     (report_tables.part2, "part2_tables.md"),
                     (report_tables.real, "real_llm_tables.md")):
        assert fn().strip() == (RESULTS / name).read_text().strip()
