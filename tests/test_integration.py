"""End-to-end checks with real processes: API, publication service and a
worker that is hard-killed (or crashes itself at an injected point)."""
import sqlite3
import time

import pytest

from harness.procs import Stack

ENV = {"HARNESS_LEASE_TTL_S": 3, "HARNESS_RETRY_INITIAL_BACKOFF_S": 0.2, "HARNESS_PUBLISH_TIMEOUT_S": 0.5,
       "PUBSVC_DROP_ACK_DELAY_S": 1.5, "HARNESS_RETRY_MAX_ATTEMPTS": 3}


@pytest.fixture
def stack(tmp_path):
    s = Stack(str(tmp_path / "run"), ENV).start(1)
    yield s
    s.stop()


def calls(s, job_id, step_name):
    c = sqlite3.connect(s.db_path)
    try:
        return c.execute("SELECT COUNT(*) FROM calls WHERE job_id=? AND step_key LIKE ?",
                         (job_id, f"%-{step_name}")).fetchone()[0]
    finally:
        c.close()


def test_crash_between_steps_resumes_without_rerunning_steps(stack):
    j = stack.create("k", tenant_id="a", faults={"crash": [{"step": "extract", "point": "after_commit"}]})
    assert stack.wait_exit("w1", 30) == 137          # worker died right after committing `extract`
    stack.start_worker("w1")                         # restart; no manual state change
    done = stack.wait_status(j["job_id"], "SUCCEEDED", 30)
    assert calls(stack, j["job_id"], "extract") == 1  # durably persisted step not executed again
    assert [s["step_name"] for s in done["steps"]] == ["retrieve", "extract", "draft", "decide", "publish"]


def test_crash_during_llm_call_retries_step_once(stack):
    j = stack.create("k", tenant_id="a", sim={"latency": {"draft": 1.0}},
                     faults={"crash": [{"step": "draft", "point": "during"}]})
    assert stack.wait_exit("w1", 30) == 137
    stack.start_worker("w1")
    done = stack.wait_status(j["job_id"], "SUCCEEDED", 30)
    assert calls(stack, j["job_id"], "draft") == 2    # repeated computation (one call lost with the worker)
    outcomes = [a["outcome"] for a in done["attempts"] if a["step_name"] == "draft"]
    assert outcomes == ["lost", "ok"]
    assert stack.pub.get("/stats").json()["duplicate_logical_publications"] == 0


def test_crash_scoped_to_one_step_instance(stack):
    j = stack.create("k", tenant_id="a", sim={"extra_research": True},
                     faults={"crash": [{"step": "draft", "point": "during", "step_key": "003-draft"}]})
    assert stack.wait_exit("w1", 30) == 137
    stack.start_worker("w1")
    done = stack.wait_status(j["job_id"], "SUCCEEDED", 30)
    drafts = [(a["step_key"], a["outcome"]) for a in done["attempts"] if a["step_name"] == "draft"]
    assert drafts == [("003-draft", "lost"), ("003-draft", "ok"), ("007-draft", "ok")]


def test_lost_ack_does_not_duplicate_publication(stack):
    j = stack.create("k", tenant_id="a", faults={"drop_ack": [1]})
    done = stack.wait_status(j["job_id"], "SUCCEEDED", 30)
    st = stack.pub.get("/stats").json()
    assert st["logical_publications"] == 1 and st["requests_by_result"] == {"created": 1, "duplicate": 1}
    assert [a["outcome"] for a in done["attempts"] if a["step_name"] == "publish"] == ["transient", "ok"]


def test_crash_after_publication_before_commit(stack):
    j = stack.create("k", tenant_id="a", faults={"crash": [{"step": "publish", "point": "after_call"}]})
    assert stack.wait_exit("w1", 30) == 137
    stack.start_worker("w1")
    stack.wait_status(j["job_id"], "SUCCEEDED", 30)
    st = stack.pub.get("/stats").json()
    assert st["logical_publications"] == 1 and st["publish_requests"] == 2


def test_confirmed_tokens_count_after_crash_before_step_commit(stack):
    j = stack.create("budget-recovery", tenant_id="a",
                     faults={"crash": [{"step": "draft", "point": "before_commit"}]})
    assert stack.wait_exit("w1", 30) == 137
    stack.start_worker("w1")
    done = stack.wait_status(j["job_id"], "SUCCEEDED", 30)
    llm_calls = [c for c in done["calls"] if c["kind"] == "llm" and c["outcome"] == "ok"]
    assert len([c for c in llm_calls if c["name"] == "draft"]) == 2
    assert done["tokens_used"] == sum(c["input_tokens"] + c["output_tokens"] for c in llm_calls)


def test_tiny_token_budget_prevents_llm_request(stack):
    j = stack.create("tiny-budget", tenant_id="a", token_budget=1)
    done = stack.wait_status(j["job_id"], "FAILED", 30)
    assert "token budget exhausted" in done["terminal_reason"]
    assert done["tokens_used"] == 0
    assert not [c for c in done["calls"] if c["kind"] == "llm"]
    assert not stack.pub.get("/publications", params={"job_id": j["job_id"]}).json()


def test_repeated_transient_errors_end_in_failed_with_reason(stack):
    j = stack.create("k", tenant_id="a", faults={"transient": {"draft": 99}})
    done = stack.wait_status(j["job_id"], ["FAILED", "SUCCEEDED"], 30)
    assert done["status"] == "FAILED"
    assert "retries exhausted" in done["terminal_reason"]
    starts = [a["started_at"] for a in done["attempts"] if a["step_name"] == "draft"]
    assert len(starts) == 3 and starts[2] - starts[1] > starts[1] - starts[0] > 0.15  # exponential back-off


def test_restart_while_waiting_preserves_wait_and_correlation(stack):
    j = stack.create("k", tenant_id="a", require_approval=True, deadline_s=60)
    w = stack.wait_status(j["job_id"], "WAITING_EVENT", 30)
    aid = w["approvals"][0]["approval_id"]
    stack.kill("w1")
    time.sleep(0.5)
    stack.start_worker("w1")
    again = stack.job(j["job_id"])
    assert again["status"] == "WAITING_EVENT" and again["waiting_approval_id"] == aid
    assert abs(again["deadline_at"] - w["deadline_at"]) < 1e-6
    assert stack.event(j["job_id"], "e1", "approval.granted", approval_id=aid)["outcome"] == "applied"
    stack.wait_status(j["job_id"], "SUCCEEDED", 30)


def test_cancel_running_job_stops_processing(stack):
    j = stack.create("k", tenant_id="a", sim={"latency": {"draft": 5.0}})
    end = time.time() + 20
    while time.time() < end:
        cur = stack.job(j["job_id"])
        if cur["next_step"] == "draft" and cur["active_step"]:
            break
        time.sleep(0.05)
    t0 = time.time()
    assert stack.cancel(j["job_id"])["outcome"] == "applied"
    time.sleep(1.5)
    done = stack.job(j["job_id"])
    assert done["status"] == "CANCELLED"
    draft = [a for a in done["attempts"] if a["step_name"] == "draft"][-1]
    assert draft["outcome"] == "aborted" and draft["ended_at"] - t0 < 1.0
    assert not done["active_step"]
    assert stack.pub.get("/stats").json()["logical_publications"] == 0
