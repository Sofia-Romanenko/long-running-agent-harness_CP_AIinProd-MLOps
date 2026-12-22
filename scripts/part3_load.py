"""Part 3 controlled load experiment: weighted fair, FIFO and capped FIFO.

Three tenants (A is heavy), two job classes (short / long steps), three
phases (steady below capacity, burst above capacity, recovery). For every
seed the identical job stream (arrival times, classes, simulated latencies)
is replayed under each policy with the same resources.

    python scripts/part3_load.py --seeds 1 2 3
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
import platform
import random
import shutil
import sqlite3
import subprocess
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
DEFAULT_OUTPUT_DIR = os.path.join(ROOT, "report", "results", "part3_controlled")

TIME_SCALE = 0.1          # nominal 1 s / 10 s LLM steps run as 0.1 s / 1.0 s
SLOTS = 4
PER_TENANT_CAP = 3
# nominal job work (slot-seconds, before time scale): short = 3 LLM x 1 s + tool 0.3 s,
# long = 3 LLM x 10 s + tool 1 s. Mean real work per job at a 70/30 mix:
MEAN_WORK = (0.7 * 3.3 + 0.3 * 31.0) * TIME_SCALE
CAPACITY_JOBS_S = SLOTS / MEAN_WORK
PHASES = [  # name, duration (s), offered load as a fraction of capacity, tenant mix
    ("steady", 60, 0.7, {"A": 0.5, "B": 0.25, "C": 0.25}),
    ("burst", 30, 2.0, {"A": 0.8, "B": 0.1, "C": 0.1}),
    ("recovery", 60, 0.4, {"A": 0.5, "B": 0.25, "C": 0.25}),
]
CLASS_MIX = {"short": 0.7, "long": 0.3}
DEADLINE_S = {"short": 30.0, "long": 60.0}
ENV_COMMON = {
    "HARNESS_TIME_SCALE": TIME_SCALE, "HARNESS_MAX_ACTIVE_STEPS": SLOTS,
    "HARNESS_MAX_QUEUED_JOBS": 120, "HARNESS_MAX_QUEUED_PER_TENANT": 80,
    "HARNESS_POLL_S": 0.01, "HARNESS_LOG_LEVEL": "WARNING", "HARNESS_AGING_S": 10,
    "HARNESS_LLM": "sim", "HARNESS_TENANT_WEIGHTS": "", "HARNESS_ALLOW_FAULTS": 0,
    "HARNESS_LEASE_TTL_S": 6.0, "HARNESS_HEARTBEAT_S": 1.0, "HARNESS_SWEEP_S": 0.25,
    "HARNESS_DEFAULT_MAX_STEPS": 12, "HARNESS_DEFAULT_TOKEN_BUDGET": 40000,
    "HARNESS_DEFAULT_PRIORITY": 0, "HARNESS_PUBLISH_TIMEOUT_S": 2.0,
    "HARNESS_RETRY_MAX_ATTEMPTS": 4, "HARNESS_RETRY_INITIAL_BACKOFF_S": 0.5,
    "HARNESS_RETRY_MULTIPLIER": 2.0, "HARNESS_RETRY_MAX_BACKOFF_S": 8.0,
    "HARNESS_RETRY_TIMEOUT_S": 30.0,
}
POLICY_ENV = {
    "fair": {"HARNESS_POLICY": "fair", "HARNESS_MAX_ACTIVE_PER_TENANT": PER_TENANT_CAP},
    "fifo": {"HARNESS_POLICY": "fifo", "HARNESS_MAX_ACTIVE_PER_TENANT": 0},
    "fifo_capped": {"HARNESS_POLICY": "fifo", "HARNESS_MAX_ACTIVE_PER_TENANT": PER_TENANT_CAP},
}


def job_stream(seed: int) -> list[dict]:
    rnd = random.Random(seed)
    out, t0 = [], 0.0
    for phase, dur, load, mix in PHASES:
        rate = load * CAPACITY_JOBS_S
        for tenant, share in mix.items():
            t = t0
            while True:
                t += rnd.expovariate(rate * share)
                if t >= t0 + dur:
                    break
                cls = "short" if rnd.random() < CLASS_MIX["short"] else "long"
                out.append({"at": t, "phase": phase, "tenant": tenant, "cls": cls})
        t0 += dur
    out.sort(key=lambda x: x["at"])
    for i, j in enumerate(out):
        j["key"] = f"s{seed}-{i:05d}"
    return out


def write_json(path: str, data: dict) -> None:
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1 if path.endswith("params.json") else None)
    os.replace(temporary, path)


def experiment_params(seeds: list[int], policies: list[str]) -> dict:
    try:
        revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    except (OSError, subprocess.SubprocessError):
        revision = None
    params = {
        "time_scale": TIME_SCALE, "slots": SLOTS, "per_tenant_cap_fair": PER_TENANT_CAP,
        "capacity_jobs_s": CAPACITY_JOBS_S, "phases": PHASES, "class_mix": CLASS_MIX,
        "deadline_s": DEADLINE_S, "env_common": ENV_COMMON,
        "policy_env": {p: POLICY_ENV[p] for p in policies}, "seeds": seeds, "policies": policies,
        "environment": {"os": platform.platform(), "machine": platform.machine(),
                        "cpu_count": os.cpu_count(), "python": platform.python_version(),
                        "sqlite": sqlite3.sqlite_version, "revision": revision,
                        "packages": {d.metadata["Name"]: d.version for d in importlib.metadata.distributions()
                                     if d.metadata["Name"]}},
    }
    # Normalize tuples to JSON arrays before comparing a resumed run.
    params = json.loads(json.dumps(params))
    params["experiment_id"] = hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()[:16]
    return params


def prepare_output(out_dir: str, params: dict) -> None:
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, "params.json")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            previous = json.load(f)
        if previous != params:
            raise SystemExit("Experiment parameters or environment changed; use a new --output-dir.")
    else:
        write_json(path, params)


def run(policy: str, seed: int, out_dir: str, experiment_id: str) -> dict:
    from harness.procs import Stack  # the workload definition is importable without HTTPX

    run_dir = os.path.join(ROOT, "var", "part3_controlled", experiment_id, f"{policy}-s{seed}")
    shutil.rmtree(run_dir, ignore_errors=True)
    s = Stack(run_dir, {**ENV_COMMON, **POLICY_ENV[policy]})
    try:
        s.start(["w1"])
    except BaseException:
        s.stop()
        raise
    stream = job_stream(seed)
    submitted, samples = [], []
    stop = threading.Event()

    def sampler(t_start):
        while not stop.is_set():
            try:
                mt = s.api.get("/metrics").json()
                mt["t"] = time.time() - t_start
                samples.append(mt)
            except Exception:
                pass
            time.sleep(0.5)

    t_start = time.time()
    th = threading.Thread(target=sampler, args=(t_start,), daemon=True)
    th.start()
    try:
        for j in stream:
            delay = t_start + j["at"] - time.time()
            if delay > 0:
                time.sleep(delay)
            r = s.api.post("/jobs", headers={"Idempotency-Key": j["key"]}, json={
                "tenant_id": j["tenant"], "job_class": j["cls"], "topic": "load test",
                "deadline_s": DEADLINE_S[j["cls"]], "require_approval": False, "sim": {"seed": j["key"]}})
            if r.status_code not in (201, 429):
                raise RuntimeError(f"Unexpected admission response: HTTP {r.status_code}: {r.text}")
            submitted.append({**j, "http": r.status_code, "job_id": r.json().get("job_id"),
                              "submitted_at": time.time() - t_start})
        # Observe the complete phase horizon, then drain unfinished work.
        horizon = sum(duration for _, duration, _, _ in PHASES)
        while True:
            mt = s.api.get("/metrics").json()
            st = mt["jobs_by_status"]
            if not any(st.get(status, 0) for status in ("QUEUED", "RUNNING", "WAITING_EVENT")) and time.time() >= t_start + horizon:
                break
            if time.time() > t_start + horizon + max(DEADLINE_S.values()) + 15:
                raise RuntimeError("Run failed to drain before its safety timeout.")
            time.sleep(0.5)
    finally:
        stop.set()
        th.join()
        s.stop()
    c = sqlite3.connect(s.db_path)
    c.row_factory = sqlite3.Row
    jobs = [dict(r) for r in c.execute(
        "SELECT job_id, tenant_id, job_class, status, created_at, started_at, finished_at, deadline_at, "
        "terminal_reason FROM jobs")]
    waits = {r["job_id"]: r for r in c.execute(
        "SELECT job_id, SUM(queue_wait_s) wait, MAX(queue_wait_s) max_step_wait, COUNT(*) steps FROM attempts "
        "GROUP BY job_id")}
    attempts = [dict(r) for r in c.execute(
        "SELECT job_id, tenant_id, step_name, started_at, ended_at, queue_wait_s, outcome FROM attempts")]
    c.close()
    for j in jobs:
        w = waits.get(j["job_id"])
        j["queue_wait_s"] = w["wait"] if w else None
        j["first_step_wait_s"] = (j["started_at"] - j["created_at"]) if j["started_at"] else None
        j["latency_s"] = (j["finished_at"] - j["created_at"]) if j["finished_at"] else None
        for k in ("created_at", "started_at", "finished_at", "deadline_at"):
            if j[k]:
                j[k] -= t_start
    for a in attempts:
        a["started_at"] -= t_start
        if a["ended_at"]:
            a["ended_at"] -= t_start
    res = {"experiment_id": experiment_id, "policy": policy, "seed": seed, "t_start": t_start,
           "submitted": submitted, "jobs": jobs,
           "attempts": attempts, "samples": samples, "duration_s": time.time() - t_start}
    write_json(os.path.join(out_dir, f"{policy}-s{seed}.json"), res)
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, nargs="+", default=[1, 2, 3])
    ap.add_argument("--policies", nargs="+", choices=list(POLICY_ENV), default=list(POLICY_ENV))
    ap.add_argument("--phase-scale", type=float, default=1.0, help="shrink phase durations (smoke runs)")
    ap.add_argument("--output-dir", default=DEFAULT_OUTPUT_DIR,
                    help="isolated output directory; reusing an identical manifest resumes completed runs")
    args = ap.parse_args()
    if args.phase_scale <= 0 or len(set(args.seeds)) != len(args.seeds) or len(set(args.policies)) != len(args.policies):
        ap.error("phase scale must be positive; seeds and policies must be unique")
    if args.phase_scale != 1.0:
        PHASES[:] = [(n, d * args.phase_scale, l, mx) for n, d, l, mx in PHASES]
    out_dir = os.path.abspath(args.output_dir)
    params = experiment_params(args.seeds, args.policies)
    prepare_output(out_dir, params)
    print(f"capacity ~{CAPACITY_JOBS_S:.2f} jobs/s; jobs per seed: "
          f"{[len(job_stream(sd)) for sd in args.seeds]}", flush=True)
    for i, seed in enumerate(args.seeds):
        offset = i % len(args.policies)
        for policy in args.policies[offset:] + args.policies[:offset]:
            path = os.path.join(out_dir, f"{policy}-s{seed}.json")
            if os.path.exists(path):
                with open(path, encoding="utf-8") as f:
                    previous = json.load(f)
                if (previous.get("experiment_id"), previous.get("policy"), previous.get("seed")) != (
                        params["experiment_id"], policy, seed):
                    raise SystemExit(f"Run metadata mismatch: {path}")
                print(f"{policy} seed={seed}: already completed", flush=True)
                continue
            t = time.time()
            r = run(policy, seed, out_dir, params["experiment_id"])
            st = {}
            for j in r["jobs"]:
                st[j["status"]] = st.get(j["status"], 0) + 1
            rej = sum(x["http"] == 429 for x in r["submitted"])
            print(f"{policy} seed={seed}: {len(r['submitted'])} submitted, rejected={rej}, {st}, "
                  f"{time.time() - t:.0f}s", flush=True)


if __name__ == "__main__":
    main()
