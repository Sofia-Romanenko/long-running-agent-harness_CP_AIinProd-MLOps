"""Part 1 experiments: worker crashes, lost acknowledgments, transient errors.

Every scenario runs REPS times against real processes (API, publication
service, worker). Results go to report/results/reproduced/part1.json and a Markdown
summary is printed.

    python scripts/part1_recovery.py [--reps 5]
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import statistics
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from harness.llm import PRICES  # noqa: E402
from harness.procs import Stack  # noqa: E402
from scripts.experiment_io import (DEFAULT_RESULTS_DIR, environment, experiment_env,
                                   output_path, run_directory, write_result)  # noqa: E402

ENV = experiment_env({"HARNESS_LLM": "sim", "HARNESS_LEASE_TTL_S": 4, "HARNESS_HEARTBEAT_S": 1, "HARNESS_RETRY_INITIAL_BACKOFF_S": 0.25,
       "HARNESS_RETRY_MAX_ATTEMPTS": 4, "HARNESS_PUBLISH_TIMEOUT_S": 0.75, "PUBSVC_DROP_ACK_DELAY_S": 2})
PIN, POUT = PRICES["claude-opus-5-5"]

SCENARIOS = {
    "baseline": dict(req={}),
    "crash_between_steps": dict(req={"faults": {"crash": [{"step": "extract", "point": "after_commit"}]}},
                                crash=True),
    "crash_during_llm_call": dict(req={"sim": {"latency": {"draft": 1.0}},
                                       "faults": {"crash": [{"step": "draft", "point": "during"}]}}, crash=True),
    "hard_kill_during_tool_call": dict(req={"sim": {"latency": {"retrieve": 2.0}}}, kill_during="retrieve"),
    "hard_kill_then_other_worker": dict(req={"sim": {"latency": {"retrieve": 2.0}}}, kill_during="retrieve",
                                        restart_as="w2"),
    "lost_ack_on_publish": dict(req={"faults": {"drop_ack": [1]}}),
    "crash_after_publish_before_commit": dict(
        req={"faults": {"crash": [{"step": "publish", "point": "after_call"}]}}, crash=True),
    "transient_then_success": dict(req={"faults": {"transient": {"draft": 2}}}),
    "transient_exhausted": dict(req={"faults": {"transient": {"draft": 99}}}, expect="FAILED"),
}


def q(db, sql, *a):
    c = sqlite3.connect(db)
    c.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in c.execute(sql, a)]
    finally:
        c.close()


def wait_active(s: Stack, job_id: str, step: str, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        j = s.api.get(f"/jobs/{job_id}", params={"detail": False}).json()
        if j["next_step"] == step and j["active_step"]:
            return
        time.sleep(0.02)
    raise TimeoutError(step)


def run_one(s: Stack, name: str, spec: dict, rep: int) -> dict:
    req = {"tenant_id": "t1", "topic": "Q3 reliability review", **spec["req"]}
    t_create = time.time()
    job = s.create(f"{name}-{rep}", **req)
    jid = job["job_id"]
    crash_t = restart_t = None
    restart_name = spec.get("restart_as", "w1")
    if spec.get("crash"):
        s.wait_exit("w1", 60)
        crash_t = time.time()
    elif spec.get("kill_during"):
        wait_active(s, jid, spec["kill_during"])
        time.sleep(0.5)                      # well inside the call
        crash_t = s.kill("w1")
    if crash_t:
        restart_t = s.start_worker(restart_name)
    done = s.wait_status(jid, ["SUCCEEDED", "FAILED", "CANCELLED", "TIMED_OUT"], 90)
    if restart_name != "w1":                 # put the stack back in its default shape
        s.kill(restart_name)
        s.start_worker("w1")
    out = {"scenario": name, "rep": rep, "job_id": jid, "status": done["status"],
           "terminal_reason": done["terminal_reason"],
           "completion_s": done["finished_at"] - done["created_at"]}
    calls = done["calls"]
    for kind in ("llm", "tool", "publish"):
        mine = [c for c in calls if c["kind"] == kind]
        out[f"{kind}_calls"] = len(mine)
        # repeated = physical calls beyond the first one for the same step instance
        out[f"repeated_{kind}_calls"] = len(mine) - len({c["step_key"] for c in mine})
    committed = {(st["step_key"], st["attempt"]) for st in done["steps"]}
    # tokens of calls whose attempt did not produce the committed result; a call
    # that died with the worker has no usage record, so estimate it as equal to
    # the committed call of the same step (same prompt).
    ok_tokens = {c["step_key"]: c["input_tokens"] + c["output_tokens"] for c in calls
                 if (c["step_key"], c["attempt"]) in committed and c["kind"] == "llm"}
    extra = 0
    extra_cost = 0.0
    for c in calls:
        if c["kind"] != "llm" or (c["step_key"], c["attempt"]) in committed:
            continue
        if c["outcome"] == "ok":          # completed, but its result was not the committed one
            tin, tout = c["input_tokens"], c["output_tokens"]
        elif c["outcome"] is None:        # in flight when the worker died: assume the provider finished it
            ref = [x for x in calls if x["step_key"] == c["step_key"] and (x["step_key"], x["attempt"]) in committed]
            tin, tout = (ref[0]["input_tokens"], ref[0]["output_tokens"]) if ref else (0, 0)
        else:                             # rejected/failed fast (e.g. 503): not billed
            tin, tout = 0, 0
        extra += tin + tout
        extra_cost += (tin * PIN + tout * POUT) / 1e6
    out["extra_llm_tokens_est"] = extra
    out["extra_cost_usd_est_opus55"] = round(extra_cost, 6)
    out["attempt_outcomes"] = [f"{a['step_key']}#{a['attempt']}:{a['outcome']}" for a in done["attempts"]]
    if restart_t:
        w = q(s.db_path, "SELECT * FROM workers WHERE name=? AND started_at>=? ORDER BY started_at LIMIT 1",
              restart_name, restart_t - 0.01)[0]
        first = q(s.db_path, "SELECT MIN(started_at) t FROM attempts WHERE job_id=? AND started_at>=?",
                  jid, w["ready_at"])[0]["t"]
        out["outage_s"] = w["ready_at"] - crash_t           # crash -> restarted worker ready
        out["worker_start_s"] = w["ready_at"] - restart_t   # process launch -> ready
        out["resume_after_ready_s"] = first - w["ready_at"] # ready -> step of this job running again
        out["recovered_leases_at_start"] = w["recovered_leases"]
        out["completion_minus_outage_s"] = out["completion_s"] - out["outage_s"]
    pubs = s.pub.get("/publications", params={"job_id": jid}).json()
    out["logical_publications"] = len(pubs)
    reqs = q(os.path.join(s.run_dir, "pubsvc.db"), "SELECT result, COUNT(*) n FROM publish_requests WHERE job_id=? GROUP BY result", jid)
    out["publish_requests"] = {r["result"]: r["n"] for r in reqs}
    out["duplicate_logical_publications"] = max(0, len(pubs) - 1)
    return out


def summarize(rows: list[dict]) -> list[dict]:
    out = []
    for name in SCENARIOS:
        rs = [r for r in rows if r["scenario"] == name]
        if not rs:
            continue
        med = lambda k: round(statistics.median(r[k] for r in rs), 3) if all(k in r for r in rs) else None  # noqa: E731
        out.append({
            "scenario": name, "n": len(rs),
            "statuses": sorted({r["status"] for r in rs}),
            "completion_s_median": med("completion_s"),
            "completion_minus_outage_s_median": med("completion_minus_outage_s"),
            "outage_s_median": med("outage_s"),
            "worker_start_s_median": med("worker_start_s"),
            "resume_after_ready_s_median": med("resume_after_ready_s"),
            "resume_after_ready_s_max": round(max(r["resume_after_ready_s"] for r in rs), 3) if "resume_after_ready_s" in rs[0] else None,
            "repeated_llm_calls": sum(r["repeated_llm_calls"] for r in rs) / len(rs),
            "repeated_tool_calls": sum(r["repeated_tool_calls"] for r in rs) / len(rs),
            "repeated_publish_calls": sum(r["repeated_publish_calls"] for r in rs) / len(rs),
            "duplicate_logical_publications": sum(r["duplicate_logical_publications"] for r in rs),
            "extra_llm_tokens_est": sum(r["extra_llm_tokens_est"] for r in rs) / len(rs),
            "extra_cost_usd_est_opus55": round(sum(r["extra_cost_usd_est_opus55"] for r in rs) / len(rs), 6),
            "terminal_reason_example": rs[0]["terminal_reason"],
        })
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--reps", type=int, default=5)
    ap.add_argument("--only", nargs="*", choices=list(SCENARIOS))
    ap.add_argument("--output-dir", default=DEFAULT_RESULTS_DIR)
    args = ap.parse_args()
    if args.reps <= 0:
        ap.error("reps must be positive")
    path = output_path(args.output_dir, "part1.json")
    metadata = environment()
    s = Stack(run_directory("part1"), ENV)
    rows = []
    try:
        s.start(["w1"])
        for name, spec in SCENARIOS.items():
            if args.only and name not in args.only and name != "baseline":
                continue
            for rep in range(args.reps):
                r = run_one(s, name, spec, rep)
                rows.append(r)
                print(f"{name:36s} rep={rep} {r['status']:9s} {r['completion_s']:6.2f}s "
                      f"llm={r['llm_calls']} tool={r['tool_calls']} pubreq={r['publish_requests']} "
                      f"resume={r.get('resume_after_ready_s', '-')}", flush=True)
        pstats = s.pub.get("/stats").json()
    finally:
        s.stop()
    summary = summarize(rows)
    write_result(path, {"environment": metadata, "env": ENV, "reps": args.reps,
                        "summary": summary, "pubsvc_stats": pstats, "runs": rows})
    print(json.dumps(summary, indent=1))
    print("pubsvc:", pstats)


if __name__ == "__main__":
    main()
