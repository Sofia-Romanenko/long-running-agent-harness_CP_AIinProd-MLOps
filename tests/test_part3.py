"""Checks of the controlled experiment design and analysis without a live stack."""
import json
from pathlib import Path

import pytest

from scripts import analyze_part3 as analysis
from scripts import part3_load as load


def test_matched_cap_isolates_scheduler():
    fair = {**load.ENV_COMMON, **load.POLICY_ENV["fair"]}
    capped = {**load.ENV_COMMON, **load.POLICY_ENV["fifo_capped"]}
    fifo = {**load.ENV_COMMON, **load.POLICY_ENV["fifo"]}
    assert {k for k in fair if fair[k] != capped[k]} == {"HARNESS_POLICY"}
    assert {k for k in fifo if fifo[k] != capped[k]} == {"HARNESS_MAX_ACTIVE_PER_TENANT"}
    assert capped["HARNESS_MAX_ACTIVE_PER_TENANT"] == 3
    assert fifo["HARNESS_MAX_ACTIVE_PER_TENANT"] == 0
    assert fair["HARNESS_LLM"] == "sim"


def test_seeded_workload_is_reproducible():
    stream = load.job_stream(1)
    assert stream == load.job_stream(1)
    assert stream != load.job_stream(2)
    assert {x["phase"] for x in stream} == {"steady", "burst", "recovery"}
    assert {x["tenant"] for x in stream} == {"A", "B", "C"}
    assert {x["cls"] for x in stream} == {"short", "long"}
    assert len({x["key"] for x in stream}) == len(stream)


def test_manifest_resume_requires_identical_configuration(tmp_path):
    params = load.experiment_params([1], list(load.POLICY_ENV))
    load.prepare_output(str(tmp_path), params)
    load.prepare_output(str(tmp_path), params)
    with pytest.raises(SystemExit, match="parameters or environment changed"):
        load.prepare_output(str(tmp_path), {**params, "slots": 2})


@pytest.fixture
def controlled_runs(tmp_path):
    params = load.experiment_params([1], list(load.POLICY_ENV))
    load.prepare_output(str(tmp_path), params)
    for policy in params["policies"]:
        raw = {
            "experiment_id": params["experiment_id"], "policy": policy, "seed": 1,
            "submitted": [{"at": 0.1, "phase": "steady", "tenant": "A", "cls": "short",
                           "key": "s1-0", "http": 201}],
            "jobs": [{"job_id": policy, "status": "SUCCEEDED", "tenant_id": "A",
                      "job_class": "short", "queue_wait_s": 0.1, "first_step_wait_s": 0.1,
                      "latency_s": 1.0, "finished_at": 1.1}],
            "attempts": [{"tenant_id": "A", "started_at": 0.2, "ended_at": 1.1}],
            "samples": [{"t": 0.1, "runnable": 1, "active_steps": 1,
                         "active_by_tenant": {"A": 1}, "oldest_runnable_age_s": 0.1}],
        }
        load.write_json(str(tmp_path / f"{policy}-s1.json"), raw)
    return tmp_path


def test_three_policy_analysis(controlled_runs):
    params, runs = analysis.load(str(controlled_runs))
    table = analysis.analyze(params, runs)
    assert set(table) == set(load.POLICY_ENV)
    assert all(v["jobs_submitted"] == 1 for v in table.values())
    assert table["fifo_capped"]["wait_by_tenant_class"]["A/short"]["wait_p95_s"] == 0.1
    assert table["fifo_capped"]["wait_by_tenant_class"]["B/long"]["wait_p95_s"] is None
    assert table["fair"]["throughput_jobs_s"]["overall"] == round(1 / 150, 3)
    assert "fifo_capped" in analysis.markdown(table)


def test_analysis_rejects_missing_run(controlled_runs):
    (controlled_runs / "fifo_capped-s1.json").unlink()
    with pytest.raises(ValueError, match="Run files mismatch"):
        analysis.load(str(controlled_runs))


@pytest.mark.parametrize("field,value,message", [
    ("experiment_id", "other", "Run metadata mismatch"),
    ("submitted", [{"at": 0.2, "phase": "steady", "tenant": "A", "cls": "short",
                    "key": "s1-0", "http": 201}], "Input stream mismatch"),
])
def test_analysis_rejects_noncomparable_runs(controlled_runs, field, value, message):
    path = controlled_runs / "fifo_capped-s1.json"
    raw = json.loads(path.read_text())
    raw[field] = value
    load.write_json(str(path), raw)
    with pytest.raises(ValueError, match=message):
        analysis.load(str(controlled_runs))


def test_historical_summary_is_unchanged():
    root = Path(load.ROOT) / "report" / "results"
    params, runs = analysis.load(str(root / "part3"))
    assert analysis.analyze(params, runs) == json.loads((root / "part3_summary.json").read_text())


def test_published_controlled_results_are_reproducible():
    root = Path(load.ROOT) / "report" / "results" / "part3_controlled"
    params, runs = analysis.load(str(root))
    assert params["seeds"] == [1, 2, 3]
    assert set(runs) == set(load.POLICY_ENV)
    for policy, rs in runs.items():
        for r in rs:
            expected = load.job_stream(r["seed"])
            assert [{k: x[k] for k in ("at", "phase", "tenant", "cls", "key")}
                    for x in r["submitted"]] == expected
            assert {x["http"] for x in r["submitted"]} <= {201, 429}
            admitted_ids = {x["job_id"] for x in r["submitted"] if x["http"] == 201}
            assert admitted_ids == {j["job_id"] for j in r["jobs"]}
            assert {j["status"] for j in r["jobs"]} <= {"SUCCEEDED", "TIMED_OUT"}
            assert all(a["ended_at"] for a in r["attempts"])
    table = analysis.analyze(params, runs)
    assert table == json.loads((root / "part3_summary.json").read_text())
    assert analysis.markdown(table).strip() == (root / "part3_tables.md").read_text().strip()
    for policy, summary in table.items():
        observed = summary["concurrency_observed"]
        assert observed["max_active_steps"] <= params["slots"]
        cap = params["policy_env"][policy]["HARNESS_MAX_ACTIVE_PER_TENANT"]
        assert observed["max_active_per_tenant"] <= (cap or params["slots"])
