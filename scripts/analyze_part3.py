"""Turn the raw Part 3 runs into tables (Markdown + JSON) and charts.

    python scripts/analyze_part3.py
"""
from __future__ import annotations

import argparse
import glob
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RES = os.path.join(ROOT, "report", "results", "part3_controlled")
TENANTS, CLASSES = ["A", "B", "C"], ["short", "long"]
COLORS = {"fair": "#2a6fdb", "fifo": "#d9822b", "fifo_capped": "#8064a2",
          "A": "#5b8def", "B": "#e3a33b", "C": "#3fb37f"}


def pct(xs, p):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    k = (len(xs) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def r2(x):
    return None if x is None else round(x, 2)


def max_overlap(intervals):
    ev = []
    for s, e in intervals:
        ev += [(s, 1), (e, -1)]
    cur = best = 0
    for _, d in sorted(ev, key=lambda x: (x[0], x[1])):
        cur += d
        best = max(best, cur)
    return best


def load(results_dir=RES):
    with open(os.path.join(results_dir, "params.json"), encoding="utf-8") as f:
        params = json.load(f)
    policies = params.get("policies", list(params["policy_env"]))
    seeds = params["seeds"]
    expected = {f"{p}-s{seed}.json" for p in policies for seed in seeds}
    present = {os.path.basename(f) for f in glob.glob(os.path.join(results_dir, "*-s*.json"))}
    if expected != present:
        raise ValueError(f"Run files mismatch: missing={sorted(expected - present)}, "
                         f"unexpected={sorted(present - expected)}")
    runs, streams = {}, {}
    for policy in policies:
        runs[policy] = []
        for seed in seeds:
            with open(os.path.join(results_dir, f"{policy}-s{seed}.json"), encoding="utf-8") as f:
                r = json.load(f)
            if (r["policy"], r["seed"], r.get("experiment_id")) != (
                    policy, seed, params.get("experiment_id")):
                raise ValueError(f"Run metadata mismatch: {policy}, seed {seed}")
            stream = [tuple(x[k] for k in ("at", "phase", "tenant", "cls", "key"))
                      for x in r["submitted"]]
            if seed in streams and streams[seed] != stream:
                raise ValueError(f"Input stream mismatch: {policy}, seed {seed}")
            streams[seed] = stream
            runs[policy].append(r)
    return params, runs


def phase_bounds(params):
    out, t = {}, 0
    for name, dur, *_ in params["phases"]:
        out[name] = (t, t + dur)
        t += dur
    return out


def analyze(params, runs):
    bounds = phase_bounds(params)
    burst_start, burst_end = bounds["burst"]
    contended_end = burst_end + (burst_end - burst_start) / 2
    horizon = max(end for _, end in bounds.values())
    table = {}
    for policy, rs in runs.items():
        jobs = [j for r in rs for j in r["jobs"]]
        done = [j for j in jobs if j["status"] == "SUCCEEDED"]
        groups = {}
        for t in TENANTS:
            for c in CLASSES:
                g = [j for j in done if j["tenant_id"] == t and j["job_class"] == c]
                per_seed = [pct([j["queue_wait_s"] for j in r["jobs"] if j["status"] == "SUCCEEDED"
                                 and j["tenant_id"] == t and j["job_class"] == c], .95) for r in rs]
                groups[f"{t}/{c}"] = {
                    "n": len(g),
                    "wait_p50_s": r2(pct([j["queue_wait_s"] for j in g], .5)),
                    "wait_p95_s": r2(pct([j["queue_wait_s"] for j in g], .95)),
                    "wait_max_s": r2(max((j["queue_wait_s"] for j in g), default=None)),
                    "wait_p95_per_seed": [r2(x) for x in per_seed],
                    "first_step_wait_p95_s": r2(pct([j["first_step_wait_s"] for j in g], .95)),
                    "latency_p50_s": r2(pct([j["latency_s"] for j in g], .5)),
                    "latency_p95_s": r2(pct([j["latency_s"] for j in g], .95)),
                }
        per_tenant = {}
        for t in TENANTS:
            sub = [x for r in rs for x in r["submitted"] if x["tenant"] == t]
            tj = [j for j in jobs if j["tenant_id"] == t]
            att = [a for r in rs for a in r["attempts"] if a["tenant_id"] == t and a["ended_at"]]
            per_tenant[t] = {
                "submitted": len(sub),
                "rejected_429": sum(x["http"] == 429 for x in sub),
                "timed_out": sum(j["status"] == "TIMED_OUT" for j in tj),
                "timed_out_by_class": {c: sum(j["status"] == "TIMED_OUT" and j["job_class"] == c for j in tj) for c in CLASSES},
                "succeeded": sum(j["status"] == "SUCCEEDED" for j in tj),
                "work_s": sum(a["ended_at"] - a["started_at"] for a in att),
                # work served while every tenant had a backlog (burst start .. +45 s)
                "work_s_contended": sum(max(0, min(a["ended_at"], contended_end) - max(a["started_at"], burst_start))
                                        for a in att),
            }
        tot = sum(v["work_s"] for v in per_tenant.values()) or 1
        tot_c = sum(v["work_s_contended"] for v in per_tenant.values()) or 1
        for v in per_tenant.values():
            v["work_share"] = round(v["work_s"] / tot, 3)
            v["work_share_contended"] = round(v["work_s_contended"] / tot_c, 3)
        throughput = {}
        for ph, (a, b) in bounds.items():
            throughput[ph] = round(sum(1 for r in rs for j in r["jobs"] if j["status"] == "SUCCEEDED"
                                       and a <= j["finished_at"] < b) / (len(rs) * (b - a)), 3)
        elapsed = sum(max(horizon if params.get("experiment_id") else 0,
                          max((j["finished_at"] for j in r["jobs"] if j["finished_at"]), default=0))
                      for r in rs)
        throughput["overall"] = round(len(done) / elapsed, 3) if elapsed else 0
        conc = {"max_active_steps": max(max_overlap([(a["started_at"], a["ended_at"]) for a in r["attempts"] if a["ended_at"]]) for r in rs),
                "max_active_per_tenant": max(max_overlap([(a["started_at"], a["ended_at"]) for a in r["attempts"]
                                                          if a["ended_at"] and a["tenant_id"] == t]) for r in rs for t in TENANTS)}
        table[policy] = {
            "runs": len(rs), "seeds": [r["seed"] for r in rs],
            "jobs_submitted": sum(len(r["submitted"]) for r in rs),
            "jobs_succeeded": len(done),
            "wait_by_tenant_class": groups,
            "per_tenant": per_tenant,
            "throughput_jobs_s": throughput,
            "max_queue_wait_s": r2(max((j["queue_wait_s"] or 0 for j in jobs), default=0)),
            "max_oldest_queued_age_s": r2(max((sm["oldest_runnable_age_s"] for r in rs for sm in r["samples"]), default=0)),
            "max_runnable_queue": max((sm["runnable"] for r in rs for sm in r["samples"]), default=0),
            "concurrency_observed": conc,
            "failed": sum(j["status"] == "FAILED" for j in jobs),
        }
    return table


def charts(params, runs, fig_dir):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    os.makedirs(fig_dir, exist_ok=True)
    policies = list(runs)
    bounds = phase_bounds(params)
    seed = min(r["seed"] for r in runs[policies[0]])
    fig, axes = plt.subplots(2, 1, figsize=(10, 6), sharex=True)
    for policy, rs in runs.items():
        r = [x for x in rs if x["seed"] == seed][0]
        t = [s["t"] for s in r["samples"]]
        axes[0].plot(t, [s["runnable"] for s in r["samples"]], label=policy, color=COLORS[policy])
        axes[1].plot(t, [s["active_steps"] for s in r["samples"]], label=policy, color=COLORS[policy], alpha=.8)
    for ax in axes:
        for name, (a, b) in bounds.items():
            ax.axvspan(a, b, color="#888", alpha=0.08 if name != "burst" else 0.18, lw=0)
        ax.grid(alpha=.3)
    axes[0].set_ylabel("runnable steps in queue")
    axes[1].set_ylabel("active steps")
    axes[1].set_xlabel(f"seconds since start (seed {seed}; shaded = burst)")
    axes[0].legend()
    fig.suptitle("Queue length and active steps over time")
    fig.tight_layout()
    fig.savefig(os.path.join(fig_dir, "queue_active_over_time.png"), dpi=120)
    plt.close(fig)

    fig, axes = plt.subplots(1, 2, figsize=(10, 4.5), sharey=True)
    for i, c in enumerate(CLASSES):
        ax = axes[i]
        x = range(len(TENANTS))
        width = 0.8 / len(policies)
        for k, policy in enumerate(policies):
            done = [j for r in runs[policy] for j in r["jobs"] if j["status"] == "SUCCEEDED" and j["job_class"] == c]
            vals = [pct([j["queue_wait_s"] for j in done if j["tenant_id"] == t], .95) for t in TENANTS]
            offset = (k - (len(policies) - 1) / 2) * width
            ax.bar([v + offset for v in x], [float("nan") if v is None else v for v in vals],
                   width=width, label=policy, color=COLORS[policy])
        ax.set_xticks(list(x), TENANTS)
        ax.set_title(f"{c} jobs: p95 queue wait (s)")
        ax.grid(axis="y", alpha=.3)
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="upper center", ncol=len(policies), frameon=False)
    fig.tight_layout(rect=(0, 0, 1, 0.91))
    fig.savefig(os.path.join(fig_dir, "p95_wait_by_tenant_class.png"), dpi=120)
    plt.close(fig)

    fig, axes = plt.subplots(len(policies), 1, figsize=(10, 3 * len(policies)), sharex=True, squeeze=False)
    for ax, policy in zip(axes[:, 0], policies):
        r = [x for x in runs[policy] if x["seed"] == seed][0]
        t = [s["t"] for s in r["samples"]]
        ys = [[s["active_by_tenant"].get(tn, 0) for s in r["samples"]] for tn in TENANTS]
        ax.stackplot(t, ys, labels=TENANTS, colors=[COLORS[tn] for tn in TENANTS], alpha=.85)
        a, b = bounds["burst"]
        ax.axvspan(a, b, color="#888", alpha=0.15, lw=0)
        ax.set_ylabel(f"{policy}: active steps")
        ax.legend(loc="upper right")
    axes[-1, 0].set_xlabel(f"seconds since start (seed {seed})")
    fig.suptitle("Execution slots by tenant")
    fig.tight_layout()
    fig.savefig(os.path.join(fig_dir, "slots_by_tenant.png"), dpi=120)
    plt.close(fig)


def markdown(table) -> str:
    out = []
    out.append("| Tenant/class | Policy | n | wait p50 (s) | wait p95 (s) | p95 per seed | wait max (s) | latency p95 (s) |")
    out.append("|---|---|---:|---:|---:|---|---:|---:|")
    for t in TENANTS:
        for c in CLASSES:
            for p in table:
                g = table[p]["wait_by_tenant_class"][f"{t}/{c}"]
                out.append(f"| {t}/{c} | {p} | {g['n']} | {g['wait_p50_s']} | {g['wait_p95_s']} | "
                           f"{', '.join(map(str, g['wait_p95_per_seed']))} | {g['wait_max_s']} | {g['latency_p95_s']} |")
    out.append("")
    out.append("| Policy | Tenant | submitted | rejected (429) | timed out (short/long) | succeeded | work share (all) | work share (contended window) |")
    out.append("|---|---|---:|---:|---|---:|---:|---:|")
    for p in table:
        for t in TENANTS:
            v = table[p]["per_tenant"][t]
            out.append(f"| {p} | {t} | {v['submitted']} | {v['rejected_429']} | {v['timed_out']} "
                       f"({v['timed_out_by_class']['short']}/{v['timed_out_by_class']['long']}) | {v['succeeded']} | "
                       f"{v['work_share']} | {v['work_share_contended']} |")
    out.append("")
    out.append("| Policy | throughput steady | burst | recovery | overall (jobs/s) | max queue wait (s) | max oldest-queued age (s) | max runnable queue | max active steps | max active per tenant |")
    out.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for p in table:
        v = table[p]
        th = v["throughput_jobs_s"]
        out.append(f"| {p} | {th['steady']} | {th['burst']} | {th['recovery']} | {th['overall']} | "
                   f"{v['max_queue_wait_s']} | {v['max_oldest_queued_age_s']} | {v['max_runnable_queue']} | "
                   f"{v['concurrency_observed']['max_active_steps']} | {v['concurrency_observed']['max_active_per_tenant']} |")
    if {"fair", "fifo", "fifo_capped"}.issubset(table):
        out.extend(["", "Fair vs. fifo_capped compares scheduling under identical limits. "
                    "FIFO vs. fifo_capped compares the effect of the tenant limit. "
                    "Wait percentiles describe successful jobs only; compare rejection and timeout counts as well."])
    return "\n".join(out)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--results-dir", default=RES, help="directory with the experiment manifest and raw runs")
    parser.add_argument("--output-dir", help="destination for tables and figures; defaults to results directory")
    args = parser.parse_args()
    params, runs = load(args.results_dir)
    table = analyze(params, runs)
    out_dir = args.output_dir or args.results_dir
    os.makedirs(out_dir, exist_ok=True)
    charts(params, runs, os.path.join(out_dir, "figures"))
    with open(os.path.join(out_dir, "part3_summary.json"), "w", encoding="utf-8") as f:
        json.dump(table, f, indent=1)
    md = markdown(table)
    with open(os.path.join(out_dir, "part3_tables.md"), "w", encoding="utf-8") as f:
        f.write(md + "\n")
    print(md)


if __name__ == "__main__":
    main()
