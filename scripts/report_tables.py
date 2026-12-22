"""Render Markdown tables for Parts 1 and 2 (and the real-model run) from the
JSON results, so the report numbers are not transcribed by hand.

    python scripts/report_tables.py
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from harness.procs import ROOT  # noqa: E402

R = os.path.join(ROOT, "report", "results", "reproduced")


def fmt(x, nd=2):
    if x is None:
        return "-"
    if isinstance(x, float):
        return f"{x:.{nd}f}"
    return str(x)


def part1() -> str:
    d = json.load(open(os.path.join(R, "part1.json")))
    out = ["| Scenario | n | final status | completion median (s) | completion minus outage (s) | outage: crash -> restarted worker ready (s) | ready -> job resumed: median / max (ms) | repeated LLM / tool / publish calls per job | duplicate logical publications | extra LLM tokens per job (est.) | extra cost per job, Opus 5.5 prices (USD) |",
           "|---|---:|---|---:|---:|---:|---|---|---:|---:|---:|"]
    for s in d["summary"]:
        resume_ms = [1000 * r["resume_after_ready_s"] for r in d["runs"]
                     if r["scenario"] == s["scenario"] and "resume_after_ready_s" in r]
        resume_median = statistics.median(resume_ms) if resume_ms else None
        resume_max = max(resume_ms) if resume_ms else None
        out.append(
            f"| {s['scenario']} | {s['n']} | {', '.join(s['statuses'])} | {fmt(s['completion_s_median'])} | "
            f"{fmt(s['completion_minus_outage_s_median'])} | {fmt(s['outage_s_median'])} | "
            f"{fmt(resume_median, 3)} / {fmt(resume_max, 3)} | "
            f"{fmt(s['repeated_llm_calls'], 1)} / {fmt(s['repeated_tool_calls'], 1)} / {fmt(s['repeated_publish_calls'], 1)} | "
            f"{s['duplicate_logical_publications']} | {fmt(s['extra_llm_tokens_est'], 0)} | {fmt(s['extra_cost_usd_est_opus55'], 5)} |")
    p = d["pubsvc_stats"]
    out.append("")
    out.append(f"Publication service over all Part 1 runs: {p['publish_requests']} publish requests "
               f"({p['requests_by_result']}), {p['logical_publications']} logical publications for "
               f"{p['jobs_with_publications']} jobs, {p['duplicate_logical_publications']} duplicates.")
    exhausted = [s for s in d["summary"] if s["scenario"] == "transient_exhausted"]
    if exhausted:
        out.append("")
        out.append("Terminal reason of the exhausted-retries scenario: `"
                   + exhausted[0]["terminal_reason_example"] + "`")
    return "\n".join(out)


def part2() -> str:
    r = json.load(open(os.path.join(R, "part2.json")))["results"]
    o = []
    a = r["1_approval_on_time"]
    o.append("| Scenario | Result |")
    o.append("|---|---|")
    o.append(f"| 1. approval on time | {a['succeeded']}/{a['jobs']} SUCCEEDED |")
    m = r["2_approval_missing_times_out"]
    o.append(f"| 2. approval never arrives | {m['jobs']}/{m['jobs']} {', '.join(m['statuses'])}; reason `{m['reason_example']}` |")
    dd = r["3_duplicate_delivery"]
    o.append(f"| 3. duplicate delivery (2 sequential + 3 concurrent copies per event) | {dd['deliveries']} deliveries for "
             f"{dd['jobs']} jobs: {dd['applied']} applied, {dd['reported_duplicate']} reported as duplicate; "
             f"{dd['approval_transitions']} approval transitions; {dd['logical_publications']} publications |")
    le = r["4_late_events"]
    o.append(f"| 4a. approval after cancellation | {le['after_cancel']['n']} events, outcome {le['after_cancel']['outcomes']}, "
             f"final {le['after_cancel']['final_statuses']} |")
    o.append(f"| 4b. approval after timeout | {le['after_timeout']['n']} events, outcome {le['after_timeout']['outcomes']}, "
             f"final {le['after_timeout']['final_statuses']} |")
    for k, v in r["5_races"].items():
        combos = "<br>".join(f"{n} x `{c.replace(' | ', ', ')}`" for c, n in v["outcome_combinations"].items())
        o.append(f"| 5. race: {k.replace('_', ' ')} ({v['trials']} trials) | {combos} |")
    rw = r["6_restart_while_waiting"]
    exp = rw["expired_during_downtime"]
    dt = exp["timed_out_after_restart_s"]
    when = (f"{dt} s after the workers were restarted" if dt >= 0
            else f"{-dt} s before the workers were restarted, i.e. while no worker was running")
    o.append(f"| 6. restart while waiting (all workers killed) | {rw['wait_state_deadline_and_approval_id_preserved']}/{rw['jobs']} "
             f"kept WAITING_EVENT, approval_id and deadline; {rw['succeeded_after_approval']}/{rw['jobs']} SUCCEEDED after approval; "
             f"a job whose deadline passed during the downtime became {exp['status']} {when} |")
    o.append("")
    o.append("| Latency | n | p50 (ms) | p95 (ms) | max (ms) |")
    o.append("|---|---:|---:|---:|---:|")
    rows = [("approval sent by client -> recorded transition timestamp", a["event_to_transition"]),
            ("approval received -> next step (publish) started", a["event_to_next_step_started"]),
            ("deadline -> recorded TIMED_OUT transition (waiting job)", m["deadline_to_TIMED_OUT"]),
            ("cancel sent -> running step aborted (processing stopped)", r["7_cancellation"]["running_step_cancel_to_processing_stopped"]),
            ("cancel sent -> CANCELLED (waiting job)", r["7_cancellation"]["waiting_cancel_to_CANCELLED"])]
    for name, x in rows:
        o.append(f"| {name} | {x['n']} | {x['p50_ms']} | {x['p95_ms']} | {x['max_ms']} |")
    g = r["global"]
    o.append("")
    o.append("| Whole Part 2 run (all scenarios) | Value |")
    o.append("|---|---:|")
    for k in ("jobs", "transitions", "invalid_transitions", "transitions_out_of_terminal_state",
              "jobs_with_more_than_one_terminal_transition", "step_results_committed_after_terminal",
              "late_step_results_discarded", "duplicate_deliveries_absorbed", "succeeded_jobs",
              "logical_publications", "duplicate_logical_publications"):
        o.append(f"| {k.replace('_', ' ')} | {g[k]} |")
    o.append(f"| events by outcome | {g['events_by_outcome']} |")
    o.append(f"| jobs by status | {g['jobs_by_status']} |")
    return "\n".join(o)


def real() -> str | None:
    p = os.path.join(R, "real_llm.json")
    if not os.path.exists(p):
        return None
    d = json.load(open(p))
    o = [f"Model `{d['model']}`, run {d['started']}.", "",
         "| Run | status | completion (s) | steps | LLM calls (not committed) | input / output tokens | estimated cost for recorded usage (USD) |",
         "|---|---|---:|---|---:|---|---:|"]
    for k, v in d["runs"].items():
        o.append(f"| {k} | {v['status']} | {v['completion_s']} | {len(v['steps'])} | {v['llm_calls']} ({v['llm_calls_not_committed']}) | "
                 f"{v['input_tokens']} / {v['output_tokens']} | {v['cost_usd']} |")
    return "\n".join(o)


def main():
    global R
    parser = argparse.ArgumentParser()
    parser.add_argument("--results-dir", default=R, help="directory containing raw experiment results")
    args = parser.parse_args()
    R = args.results_dir
    for name, fn in (("part1_tables.md", part1), ("part2_tables.md", part2), ("real_llm_tables.md", real)):
        try:
            md = fn()
        except FileNotFoundError:
            md = None
        if md:
            with open(os.path.join(R, name), "w") as f:
                f.write(md + "\n")
            print(f"## {name}\n{md}\n")


if __name__ == "__main__":
    main()
