"""Runs with a real model (Anthropic API). Needs credentials in the
environment or .env (`ant auth login`, or ANTHROPIC_API_KEY).

1. A full job: retrieve -> extract -> draft -> decide (model chooses) ->
   approval requested -> rejected with feedback -> revise -> decide ->
   approval granted -> publish.
2. The same flow with the worker crashing while the `draft` call is in
   flight, to measure the real cost of the repeated call.

    python scripts/real_llm_demo.py [--model claude-opus-5-5]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from harness.config import load_env_file  # noqa: E402
from harness.procs import Stack  # noqa: E402
from scripts.experiment_io import (DEFAULT_RESULTS_DIR, environment, experiment_env,
                                   output_path, run_directory, write_result)  # noqa: E402

TOPIC = "Q3 reliability review of the Lumen field-service platform"


def run_job(s: Stack, key: str, crash: bool) -> dict:
    req = {"tenant_id": "demo", "topic": TOPIC, "require_approval": True, "deadline_s": 900}
    if crash:
        # first draft only: the model may ask for more research and draft again
        req["faults"] = {"crash": [{"step": "draft", "point": "during", "step_key": "003-draft"}]}
    j = s.create(key, **req)
    jid = j["job_id"]
    if crash:
        s.wait_exit("w1", 300)
        print("worker crashed during the draft call; restarting", flush=True)
        s.start_worker("w1")
    w = s.wait_status(jid, ["WAITING_EVENT", "FAILED", "CANCELLED", "TIMED_OUT"], 300)
    if w["status"] != "WAITING_EVENT":
        return w
    print(f"--- draft for approval {w['waiting_approval_id']} ---\n{w['context']['draft']}\n", flush=True)
    s.event(jid, f"{key}-reject", "approval.rejected", approval_id=w["waiting_approval_id"],
            comment="Add a short 'Risks for Q4' section and keep it under 250 words.")
    w2 = s.wait_status(jid, ["WAITING_EVENT", "FAILED", "CANCELLED", "TIMED_OUT"], 300)
    if w2["status"] != "WAITING_EVENT":
        return w2
    print(f"--- revised draft ---\n{w2['context']['draft']}\n", flush=True)
    s.event(jid, f"{key}-approve", "approval.granted", approval_id=w2["waiting_approval_id"])
    return s.wait_status(jid, ["SUCCEEDED", "FAILED", "TIMED_OUT"], 300)


def summarize(job: dict) -> dict:
    calls = [c for c in job["calls"] if c["kind"] == "llm"]
    committed = {(st["step_key"], st["attempt"]) for st in job["steps"]}
    return {
        "job_id": job["job_id"], "status": job["status"], "terminal_reason": job["terminal_reason"],
        "completion_s": round(job["finished_at"] - job["created_at"], 2),
        "steps": [st["step_key"] for st in job["steps"]],
        "decisions": [st["output"] for st in job["steps"] if st["step_name"] == "decide"],
        "llm_calls": len(calls),
        "llm_calls_not_committed": sum((c["step_key"], c["attempt"]) not in committed for c in calls),
        "input_tokens": sum(c["input_tokens"] for c in calls),
        "output_tokens": sum(c["output_tokens"] for c in calls),
        "cost_usd": round(sum(c["cost_usd"] for c in calls), 5),
        "calls": [{k: c[k] for k in ("step_key", "attempt", "name", "outcome", "input_tokens", "output_tokens",
                                     "cost_usd")} | {"duration_s": round((c["ended_at"] or c["started_at"]) - c["started_at"], 2)}
                  for c in calls],
        "attempts": [f"{a['step_key']}#{a['attempt']}:{a['outcome']}" for a in job["attempts"]],
        "publication_id": job["context"].get("publication_id"),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="claude-opus-5-5")
    ap.add_argument("--skip-crash", action="store_true")
    ap.add_argument("--output-dir", default=DEFAULT_RESULTS_DIR)
    args = ap.parse_args()
    path = output_path(args.output_dir, "real_llm.json")
    metadata = environment()
    load_env_file()
    try:  # fail fast without credentials (free metadata call)
        import anthropic
        anthropic.Anthropic().models.retrieve(args.model)
    except Exception as e:
        sys.exit(f"Anthropic model check failed ({type(e).__name__}). "
                 "Check ANTHROPIC_API_KEY and model access, then retry.")
    env = experiment_env({"HARNESS_LLM": "anthropic", "HARNESS_LLM_MODEL": args.model,
                          "HARNESS_RETRY_TIMEOUT_S": 180, "HARNESS_LEASE_TTL_S": 10})
    s = Stack(run_directory("real_llm"), env)
    out = {"environment": metadata, "env": env, "model": args.model,
           "started": time.strftime("%Y-%m-%d %H:%M:%S"), "runs": {}}
    try:
        s.start(["w1"])
        out["runs"]["normal"] = summarize(run_job(s, "real-1", crash=False))
        if not args.skip_crash and out["runs"]["normal"]["status"] == "SUCCEEDED":
            out["runs"]["crash_during_draft"] = summarize(run_job(s, "real-2", crash=True))
        elif not args.skip_crash:
            print("Normal run did not succeed; skipping the paid crash run.", flush=True)
        out["pubsvc"] = s.pub.get("/stats").json()
    finally:
        s.stop()
    write_result(path, out)
    print(json.dumps({k: {kk: vv for kk, vv in v.items() if kk != "calls"} for k, v in out["runs"].items()}, indent=1))


if __name__ == "__main__":
    main()
