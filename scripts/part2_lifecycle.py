"""Part 2 experiments: approvals, deadlines, duplicates, late events, races,
restart while waiting, cancellation latency. Two worker processes.

    python scripts/part2_lifecycle.py [--n 30]
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sqlite3
import statistics
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from harness import models as m  # noqa: E402
from harness.procs import Stack  # noqa: E402
from scripts.experiment_io import (DEFAULT_RESULTS_DIR, environment, experiment_env,
                                   output_path, run_directory, write_result)  # noqa: E402

ENV = experiment_env({"HARNESS_LLM": "sim", "HARNESS_LEASE_TTL_S": 4, "HARNESS_HEARTBEAT_S": 1, "HARNESS_SWEEP_S": 0.25,
       "HARNESS_MAX_ACTIVE_STEPS": 8, "HARNESS_MAX_ACTIVE_PER_TENANT": 8})
TERMINAL = ("SUCCEEDED", "FAILED", "CANCELLED", "TIMED_OUT")


def pct(xs, p):
    xs = sorted(xs)
    if not xs:
        return None
    k = (len(xs) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def dist(xs):
    return {"n": len(xs), "p50_ms": round(pct(xs, .5) * 1000, 2), "p95_ms": round(pct(xs, .95) * 1000, 2),
            "max_ms": round(max(xs) * 1000, 2)} if xs else {"n": 0}


class Exp:
    def __init__(self, s: Stack, n: int):
        self.s, self.n, self.res, self.seq = s, n, {}, 0

    def q(self, sql, *a):
        c = sqlite3.connect(self.s.db_path)
        c.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in c.execute(sql, a)]
        finally:
            c.close()

    def new(self, tenant="t1", **req) -> str:
        self.seq += 1
        return self.s.create(f"p2-{self.seq}", tenant_id=tenant, **req)["job_id"]

    def waiting(self, jid, timeout=60) -> dict:
        return self.s.wait_status(jid, "WAITING_EVENT", timeout)

    def trans_at(self, jid, to, event_id=None):
        rows = self.q("SELECT at FROM transitions WHERE job_id=? AND to_status=? AND (? IS NULL OR event_id=?) "
                      "ORDER BY id", jid, to, event_id, event_id)
        return rows[0]["at"] if rows else None

    # 1 ---------------------------------------------------------------
    def approval_on_time(self):
        jobs = [self.new(require_approval=True, deadline_s=120) for _ in range(self.n)]
        waits = {j: self.waiting(j) for j in jobs}
        lat_transition, lat_resume = [], []
        for j, w in waits.items():
            ev = f"ok-{j}"
            t0 = time.time()
            r = self.s.event(j, ev, m.EV_APPROVAL_GRANTED, approval_id=w["approvals"][0]["approval_id"])
            assert r["outcome"] == "applied", r
            lat_transition.append(self.trans_at(j, "RUNNING", ev) - t0)
            time.sleep(0.02)
        for j in jobs:
            d = self.s.wait_status(j, TERMINAL, 60)
            assert d["status"] == "SUCCEEDED"
            ev_t = [e for e in d["events"] if e["event_id"] == f"ok-{j}"][0]["received_at"]
            pub = [a for a in d["attempts"] if a["step_name"] == "publish"][0]["started_at"]
            lat_resume.append(pub - ev_t)
        self.res["1_approval_on_time"] = {
            "jobs": len(jobs), "succeeded": len(jobs),
            "event_to_transition": dist(lat_transition),
            "event_to_next_step_started": dist(lat_resume)}

    # 2 ---------------------------------------------------------------
    def approval_missing(self):
        k = max(5, self.n // 4)
        jobs = [self.new(require_approval=True, deadline_s=4) for _ in range(k)]
        lateness, statuses = [], []
        for j in jobs:
            d = self.s.wait_status(j, TERMINAL, 30)
            statuses.append(d["status"])
            lateness.append(self.trans_at(j, "TIMED_OUT") - d["deadline_at"])
        self.res["2_approval_missing_times_out"] = {
            "jobs": k, "statuses": sorted(set(statuses)), "deadline_to_TIMED_OUT": dist(lateness),
            "reason_example": d["terminal_reason"]}

    # 3 ---------------------------------------------------------------
    def duplicates(self):
        k = max(5, self.n // 3)
        jobs = [self.new(require_approval=True) for _ in range(k)]
        outcomes = []
        for j in jobs:
            aid = self.waiting(j)["approvals"][0]["approval_id"]
            ev = f"dup-{j}"
            outcomes.append(self.s.event(j, ev, m.EV_APPROVAL_GRANTED, approval_id=aid))
            outcomes.append(self.s.event(j, ev, m.EV_APPROVAL_GRANTED, approval_id=aid))
            ths = [threading.Thread(target=lambda: outcomes.append(
                self.s.event(j, ev, m.EV_APPROVAL_GRANTED, approval_id=aid))) for _ in range(3)]
            [t.start() for t in ths]
            [t.join() for t in ths]
        for j in jobs:
            self.s.wait_status(j, TERMINAL, 60)
        transitions = sum(len(self.q("SELECT 1 FROM transitions WHERE job_id=? AND from_status='WAITING_EVENT' "
                                     "AND to_status='RUNNING'", j)) for j in jobs)
        pubs = sum(len(self.s.pub.get("/publications", params={"job_id": j}).json()) for j in jobs)
        self.res["3_duplicate_delivery"] = {
            "jobs": k, "deliveries": len(outcomes), "applied": sum(not o["duplicate"] for o in outcomes),
            "reported_duplicate": sum(o["duplicate"] for o in outcomes),
            "approval_transitions": transitions, "logical_publications": pubs}

    # 4 ---------------------------------------------------------------
    def late_events(self):
        k = max(5, self.n // 4)
        res = {"after_cancel": [], "after_timeout": []}
        for i in range(k):
            j = self.new(require_approval=True)
            aid = self.waiting(j)["approvals"][0]["approval_id"]
            self.s.cancel(j)
            r = self.s.event(j, f"late-c-{j}", m.EV_APPROVAL_GRANTED, approval_id=aid)
            res["after_cancel"].append((r["outcome"], self.s.job(j)["status"]))
        jobs = [(self.new(require_approval=True, deadline_s=3)) for _ in range(k)]
        aids = {j: self.waiting(j)["approvals"][0]["approval_id"] for j in jobs}
        for j in jobs:
            self.s.wait_status(j, TERMINAL, 20)
            r = self.s.event(j, f"late-t-{j}", m.EV_APPROVAL_GRANTED, approval_id=aids[j])
            res["after_timeout"].append((r["outcome"], self.s.job(j)["status"]))
        self.res["4_late_events"] = {key: {"n": len(v), "outcomes": sorted({o for o, _ in v}),
                                           "final_statuses": sorted({st for _, st in v})} for key, v in res.items()}

    # 5 ---------------------------------------------------------------
    def races(self):
        rnd = random.Random(7)
        out = {"approval_vs_cancel": [], "cancel_vs_step_completion": [], "approval_vs_cancel_vs_deadline": []}
        # 5a: approval and cancellation released together
        for i in range(self.n):
            j = self.new(require_approval=True)
            aid = self.waiting(j)["approvals"][0]["approval_id"]
            bar = threading.Barrier(2)
            rs = {}
            def fire(kind):
                bar.wait()
                rs[kind] = (self.s.event(j, f"ra-{j}", m.EV_APPROVAL_GRANTED, approval_id=aid) if kind == "approve"
                            else self.s.cancel(j, f"rc-{j}"))
            ths = [threading.Thread(target=fire, args=(k,)) for k in ("approve", "cancel")]
            [t.start() for t in ths]
            [t.join() for t in ths]
            d = self.s.wait_status(j, TERMINAL, 30)
            first = self.q("SELECT event_id FROM transitions WHERE job_id=? AND event_id IN (?,?) ORDER BY id LIMIT 1",
                           j, f"ra-{j}", f"rc-{j}")
            out["approval_vs_cancel"].append({"approve": rs["approve"]["outcome"], "cancel": rs["cancel"]["outcome"],
                                              "first": first[0]["event_id"][:2] if first else None,
                                              "final": d["status"]})
        # 5b: cancellation sent around the moment the running step completes
        for i in range(self.n):
            j = self.new(sim={"latency": {"draft": 1.0}})
            end = time.time() + 30
            while time.time() < end:
                cur = self.s.job(j)
                att = [a for a in cur["attempts"] if a["step_name"] == "draft"]
                if att:
                    break
                time.sleep(0.01)
            start = att[0]["started_at"]
            target = start + rnd.uniform(0.75, 1.25)    # step takes 0.8..1.2 s (seeded jitter)
            time.sleep(max(0, target - time.time()))
            r = self.s.cancel(j, f"cs-{j}")
            d = self.s.wait_status(j, TERMINAL, 30)
            cancel_at = self.trans_at(j, "CANCELLED")
            draft_done = [st for st in d["steps"] if st["step_name"] == "draft"]
            after = [st for st in d["steps"] if cancel_at and st["completed_at"] > cancel_at]
            out["cancel_vs_step_completion"].append({
                "cancel": r["outcome"], "final": d["status"],
                "draft_committed_before_cancel": bool(draft_done),
                "steps_committed_after_cancel": len(after)})
        # 5c: approval + cancellation fired exactly at the deadline
        for i in range(max(10, self.n // 2)):
            j = self.new(require_approval=True, deadline_s=3)
            w = self.waiting(j)
            aid = w["approvals"][0]["approval_id"]
            time.sleep(max(0, w["deadline_at"] - time.time() - 0.005))
            bar = threading.Barrier(2)
            rs = {}
            def fire2(kind):
                bar.wait()
                rs[kind] = (self.s.event(j, f"da-{j}", m.EV_APPROVAL_GRANTED, approval_id=aid) if kind == "approve"
                            else self.s.cancel(j, f"dc-{j}"))
            ths = [threading.Thread(target=fire2, args=(k,)) for k in ("approve", "cancel")]
            [t.start() for t in ths]
            [t.join() for t in ths]
            d = self.s.wait_status(j, TERMINAL, 30)
            out["approval_vs_cancel_vs_deadline"].append(
                {"approve": rs["approve"]["outcome"], "cancel": rs["cancel"]["outcome"], "final": d["status"]})
        summary = {}
        for k, v in out.items():
            combos = {}
            for r in v:
                key = " | ".join(f"{a}={b}" for a, b in r.items())
                combos[key] = combos.get(key, 0) + 1
            summary[k] = {"trials": len(v), "outcome_combinations": combos}
        self.res["5_races"] = summary

    # 6 ---------------------------------------------------------------
    def restart_while_waiting(self):
        k = 5
        jobs = [self.new(require_approval=True, deadline_s=90) for _ in range(k)]
        before = {j: self.waiting(j) for j in jobs}
        short = self.new(require_approval=True, deadline_s=4)    # its deadline expires while workers are down
        sw = self.waiting(short)
        self.s.kill("w1")
        self.s.kill("w2")
        time.sleep(max(0, sw["deadline_at"] - time.time()) + 1.0)
        t_restart = time.time()
        self.s.start_worker("w1")
        self.s.start_worker("w2")
        preserved = 0
        for j in jobs:
            a = self.s.job(j)
            b = before[j]
            preserved += (a["status"] == "WAITING_EVENT" and a["waiting_approval_id"] == b["waiting_approval_id"]
                          and a["deadline_at"] == b["deadline_at"])
            self.s.event(j, f"rw-{j}", m.EV_APPROVAL_GRANTED, approval_id=b["waiting_approval_id"])
        ok = sum(self.s.wait_status(j, TERMINAL, 60)["status"] == "SUCCEEDED" for j in jobs)
        sd = self.s.wait_status(short, TERMINAL, 30)
        self.res["6_restart_while_waiting"] = {
            "jobs": k, "wait_state_deadline_and_approval_id_preserved": preserved, "succeeded_after_approval": ok,
            "expired_during_downtime": {"status": sd["status"],
                                        "timed_out_after_restart_s": round(self.trans_at(short, "TIMED_OUT") - t_restart, 3)}}

    # 7 ---------------------------------------------------------------
    def cancel_stop_time(self):
        stop, queued, waiting = [], [], []
        for i in range(self.n):
            j = self.new(sim={"latency": {"draft": 3.0}})
            end = time.time() + 30
            while time.time() < end:
                cur = self.s.api.get(f"/jobs/{j}", params={"detail": False}).json()
                if cur["next_step"] == "draft" and cur["active_step"]:
                    break
                time.sleep(0.01)
            time.sleep(0.3)
            t0 = time.time()
            self.s.cancel(j)
            for _ in range(200):
                att = [a for a in self.s.job(j)["attempts"] if a["step_name"] == "draft"][-1]
                if att["ended_at"]:
                    break
                time.sleep(0.02)
            stop.append(att["ended_at"] - t0)
            assert att["outcome"] == "aborted", att
        # queued: block the slots of a dedicated tenant? simpler: a job whose deadline-free wait is in the queue
        for i in range(5):
            j = self.new(require_approval=True)
            self.waiting(j)
            t0 = time.time()
            self.s.cancel(j)
            waiting.append(self.trans_at(j, "CANCELLED") - t0)
        self.res["7_cancellation"] = {"running_step_cancel_to_processing_stopped": dist(stop),
                                      "waiting_cancel_to_CANCELLED": dist(waiting)}

    # --------------------------------------------------------------------
    def global_metrics(self):
        trans = self.q("SELECT * FROM transitions ORDER BY id")
        invalid = [t for t in trans if t["to_status"] not in m.ALLOWED[t["from_status"]]]
        from_terminal = [t for t in trans if t["from_status"] in TERMINAL]
        multi_terminal = self.q("SELECT job_id, COUNT(*) n FROM transitions WHERE to_status IN "
                                "('SUCCEEDED','FAILED','CANCELLED','TIMED_OUT') GROUP BY job_id HAVING n > 1")
        steps_after_terminal = self.q(
            "SELECT COUNT(*) n FROM step_results s JOIN jobs j USING(job_id) WHERE s.completed_at > j.finished_at")[0]["n"]
        ev = self.q("SELECT outcome, COUNT(*) n, SUM(deliveries - 1) dup FROM events GROUP BY outcome")
        pstats = self.s.pub.get("/stats").json()
        succeeded = self.q("SELECT COUNT(*) n FROM jobs WHERE status='SUCCEEDED'")[0]["n"]
        late_discarded = self.q("SELECT COUNT(*) n FROM attempts WHERE outcome='discarded'")[0]["n"]
        self.res["global"] = {
            "jobs": self.q("SELECT COUNT(*) n FROM jobs")[0]["n"],
            "jobs_by_status": {r["status"]: r["n"] for r in self.q("SELECT status, COUNT(*) n FROM jobs GROUP BY status")},
            "transitions": len(trans),
            "invalid_transitions": len(invalid),
            "transitions_out_of_terminal_state": len(from_terminal),
            "jobs_with_more_than_one_terminal_transition": len(multi_terminal),
            "step_results_committed_after_terminal": steps_after_terminal,
            "late_step_results_discarded": late_discarded,
            "events_by_outcome": {r["outcome"]: r["n"] for r in ev},
            "duplicate_deliveries_absorbed": sum(r["dup"] or 0 for r in ev),
            "succeeded_jobs": succeeded,
            "logical_publications": pstats["logical_publications"],
            "duplicate_logical_publications": pstats["duplicate_logical_publications"],
            "publication_for_every_succeeded_job": succeeded == pstats["jobs_with_publications"],
        }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=30)
    ap.add_argument("--output-dir", default=DEFAULT_RESULTS_DIR)
    args = ap.parse_args()
    if args.n <= 0:
        ap.error("n must be positive")
    path = output_path(args.output_dir, "part2.json")
    metadata = environment()
    s = Stack(run_directory("part2"), ENV)
    e = Exp(s, args.n)
    try:
        s.start(["w1", "w2"])
        for name in ("approval_on_time", "approval_missing", "duplicates", "late_events", "races",
                     "restart_while_waiting", "cancel_stop_time"):
            t = time.time()
            getattr(e, name)()
            print(f"{name}: done in {time.time() - t:.1f}s", flush=True)
        e.global_metrics()
    finally:
        s.stop()
    write_result(path, {"environment": metadata, "env": ENV, "n": args.n, "results": e.res})
    print(json.dumps(e.res, indent=1))


if __name__ == "__main__":
    main()
