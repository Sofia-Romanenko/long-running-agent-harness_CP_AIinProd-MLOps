# Report: long-running agent tasks and an event-driven harness

Design and setup are described in the [README](../README.md). This report
holds the measurements, their interpretation and the stated limitations.
All raw data is in [report/results](results); measurement tables are generated
from it (`scripts/report_tables.py`, `scripts/analyze_part3.py`,
`scripts/build_report.py`).

## 0. Environment and method

All primary measurements in this report were performed on the same macOS
machine with the locked dependencies. Parts 1, 2 and 4 were reproduced on
revision `0c769f4`; Part 3 was measured on revision `2e02a6a`, after the
correctness fixes and before the changes to the reproduction scripts.
The original Windows results remain in `results/` for historical reference
and are not pooled with the new results.

| Item | Value |
|---|---|
| Machine | x86-64 Mac, 16 logical CPUs |
| OS | macOS 26.4.1 |
| Python | 3.13.9 (venv), dependencies pinned in `requirements.lock` |
| Store | SQLite 3.50.4 (WAL, `synchronous=FULL`) |
| Processes | API (uvicorn), publication service (uvicorn), 1-2 worker processes, all separate OS processes started by `harness/procs.py` |
| LLM | **simulated** for Parts 1-3; the **real-model** runs against Anthropic Claude are reported separately in section 4 |
| Failure injection | `os._exit(137)` inside the worker at a named point, or `SIGKILL` from outside |
| Reproduction metadata | [Part 1](results/reproduced/part1.json), [Part 2](results/reproduced/part2.json), [Part 3](results/part3_controlled/params.json), [real model](results/reproduced/real_llm.json) |

To rebuild the published report without new provider calls:

```bash
python scripts/report_tables.py --results-dir report/results/reproduced
python scripts/analyze_part3.py
python scripts/build_report.py
```

Simulated LLM latencies: `standard` jobs 0.4 s per LLM call and 0.15 s per
tool call (Parts 1-2, unless a scenario overrides one step); load-test jobs
use `short` (1 s LLM, 0.3 s tool) and `long` (10 s LLM, 1 s tool) nominal
latencies with a time scale of 0.1 (see Part 3). Latency jitter (±20 %) is
seeded per job, so repeated runs replay the same work. Token counts of the
simulator are `characters / 4` of prompt and output; costs are what those
tokens would cost using the harness's configured Opus 5.5 rates ($4 / $20 per million input /
output tokens) and are labelled as estimates.

## 1. Part 1 - an agent that survives a restart

Setup: one worker `w1`, lease TTL 4 s, heartbeat 1 s, 4 attempts per step,
back-off 0.25 s × 2^n, publication HTTP timeout 0.75 s; the publication
service withholds a `drop_ack` response for 2 s. Every scenario was run 5
times (`python scripts/part1_recovery.py --reps 5`), each on a new job.

{{part1_tables}}

Column definitions: *outage* is the time from the crash to the restarted
worker reporting ready (about 0.32 s, almost all Python process start-up);
*ready -> job resumed* is from that moment to the first attempt of the
affected job starting; *completion minus outage* removes the downtime from the
job's end-to-end time; *repeated calls* are physical calls beyond the first
for the same step instance (`calls` table); *extra tokens* are those of LLM
calls whose result was not the committed one (a call that died with the
worker is estimated as if the provider completed it; a call that failed fast,
e.g. HTTP 503, is counted as unbilled).

### Findings

* **Crash between steps** (`extract` committed, worker killed before the next
  claim): the restarted worker continued with `draft`. `extract` was executed
  exactly once in all runs (0 repeated calls). Without the outage the job took
  nearly as long as the baseline (1.58 s vs. 1.52 s median).
* **Crash during an LLM call** (`draft`, killed half-way through the call):
  the in-flight attempt was marked `lost`, the step re-ran on restart and the
  job succeeded. Cost of recovery: exactly one repeated LLM call per job
  (~325 simulated tokens, ≈ $0.004 at Opus 5.5 prices) plus the step's
  elapsed time before the crash. **Uncertain outcome:** we cannot know whether
  the provider finished the lost call (and billed it); we therefore count it
  as billed. Because LLM and tool calls have no external side effect,
  repeating them is a repeated *computation*, not a duplicate *side effect*.
* **Hard kill during a tool call**: same picture for the document tool (one
  repeated tool call).
* **Detection of worker loss without a restart of the same worker**
  (`hard_kill_then_other_worker`: `w1` killed, a different worker `w2`
  started): `w2` cannot know that `w1` is dead, so it waits until the lease
  expires. The job resumed 3.17 s (median; max 3.63 s) after `w2` was ready, i.e.
  TTL minus the time since `w1`'s last renewal. When the *same* worker name
  restarts, it expires its predecessor's leases at start-up and resumes in
  under 1 ms in the observed same-name restarts. The TTL is the knob: shorter detects loss faster but risks
  expiring a live but stalled worker (its late result would then be discarded
  by the fencing epoch, so this costs work, not correctness).
* **Lost acknowledgment** (`drop_ack`: the service committed the publication
  and withheld the response past the 0.75 s client timeout): the attempt failed
  as transient ("outcome uncertain"), the retry sent the same idempotency key
  and got the original `publication_id` back with `duplicate: true`. One
  repeated publish request per job, **0 duplicate logical publications**.
* **Crash after the publication call, before the commit**: the same mechanism
  through a different path (lease recovery instead of a timeout): one repeated
  request, 0 duplicates.
* **Transient errors**: with 2 failing attempts the step succeeded on attempt 3
  after back-offs of 0.25 s and 0.5 s. With errors on every attempt the job
  became `FAILED` after 4 attempts with the reason shown above. The 2-3
  repeated calls failed fast and are counted as unbilled.

Over all Part 1 runs the publication service received 50 publish requests
for 40 succeeded jobs and stored exactly 40 publications.

### Guarantees achieved (and not claimed)

| Operation | Guarantee | Boundary where it was demonstrated |
|---|---|---|
| step result + next-step scheduling | exactly once per step instance | harness database (fencing epoch + one transaction) |
| step body, LLM call, tool call | at least once (repeated after crash / lease loss / transient error) | - |
| report publication | exactly one logical publication per job | harness + publication service (idempotency key), under lost acks and crashes |
| report save | idempotent (upsert by job id) | harness database |
| outgoing notifications | at least once delivery, deduplicated by the receiver | harness outbox + publication service |

No exactly-once claim is made for LLM calls, tool calls or tokens.
Recovery timings are empirical results from five repetitions per scenario,
not service-level guarantees.

{{part2_section}}

{{part3_section}}

{{real_llm_section}}

{{answers}}

## Limitations

* Single host: SQLite serializes writers. Multiple worker processes are
  supported on one machine; multi-node deployments need the PostgreSQL port
  (same schema, `SKIP LOCKED` claims).
* Scheduling only at step boundaries; a running 10 s step is never preempted.
* Lease-based failure detection is bounded below by the TTL when a different
  worker must take over; the same-name restart path is immediate.
* Parts 1-3 use the LLM simulator; the two real-model runs demonstrate
  actual provider integration and recovery, not a population-wide latency
  benchmark. Cost is an estimate based on recorded token usage, not an
  invoice; usage for a lost response may be unknown.
* The publish commit phase is not preempted by cancellation or the job
  deadline, to avoid retracting a possibly registered publication. Bounded
  publish retries still apply. The deadline is therefore not a strict
  end-to-end completion guarantee once publication has started.
* Part 2 measures client-send to the atomic transaction timestamp as a
  practical event-handling latency proxy. The event and transition share a
  logical timestamp; this instrumentation does not isolate HTTP ingress,
  lock acquisition and commit latency separately.
* The publication service is a test double with an idempotency key; a real
  receiver without one would need a read-before-write reconciliation step.
* Load experiments run at a 0.1 time scale (see Part 3), so fixed overheads
  (a few ms per commit and HTTP call) weigh ~10 × more relative to step
  durations than they would at the nominal 1 s / 10 s step lengths.
