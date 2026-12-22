# Report: long-running agent tasks and an event-driven harness

Design and setup are described in the [README](../README.md). This report
holds the measurements, their interpretation and the stated limitations.
All raw data is in [report/results](results); every table below is generated
from it (`scripts/report_tables.py`, `scripts/analyze_part3.py`,
`scripts/build_report.py`).

## 0. Environment and method

Parts 1, 2 and 4 retain the original Windows measurements described below.
Part 3 reports the subsequent controlled macOS experiment with three policies
and a separate environment manifest. The two environments are not pooled.

| Item | Value |
|---|---|
| Machine | AMD Ryzen 9 7900X3D (12 cores / 24 threads), 63 GB RAM, NVMe SSD |
| OS | Windows 11 Home |
| Python | 3.13 (venv), dependencies pinned in `requirements.lock` |
| Store | SQLite 3.50 (WAL, `synchronous=FULL`) |
| Processes | API (uvicorn), publication service (uvicorn), 1-2 worker processes, all separate OS processes started by `harness/procs.py` |
| LLM | **simulated** for Parts 1-3 (deterministic latency and fault injection, `harness/llm.py`); the **real-model** run is reported separately in section 4 |
| Failure injection | `os._exit(137)` inside the worker at a named point, or `TerminateProcess` from outside (equivalent to `SIGKILL`) |

Simulated LLM latencies: `standard` jobs 0.4 s per LLM call and 0.15 s per
tool call (Parts 1-2, unless a scenario overrides one step); load-test jobs
use `short` (1 s LLM, 0.3 s tool) and `long` (10 s LLM, 1 s tool) nominal
latencies with a time scale of 0.1 (see Part 3). Latency jitter (±20 %) is
seeded per job, so repeated runs replay the same work. Token counts of the
simulator are `characters / 4` of prompt and output; costs are what those
tokens would cost at Claude Opus 5.5 list prices ($4 / $20 per million input /
output tokens) and are labelled as estimates.

## 1. Part 1 - an agent that survives a restart

Setup: one worker `w1`, lease TTL 4 s, heartbeat 1 s, 4 attempts per step,
back-off 0.25 s × 2^n, publication HTTP timeout 0.75 s; the publication
service withholds a `drop_ack` response for 2 s. Every scenario was run 5
times (`python scripts/part1_recovery.py --reps 5`), each on a new job.

| Scenario | n | final status | completion median (s) | completion minus outage (s) | outage: crash -> restarted worker ready (s) | ready -> job resumed: median / max (s) | repeated LLM / tool / publish calls per job | duplicate logical publications | extra LLM tokens per job (est.) | extra cost per job, Opus 5.5 prices (USD) |
|---|---:|---|---:|---:|---:|---|---|---:|---:|---:|
| baseline | 5 | SUCCEEDED | 1.64 | - | - | - / - | 0.0 / 0.0 / 0.0 | 0 | 0 | 0.00000 |
| crash_between_steps | 5 | SUCCEEDED | 2.37 | 1.66 | 0.73 | 0.001 / 0.001 | 0.0 / 0.0 / 0.0 | 0 | 0 | 0.00000 |
| crash_during_llm_call | 5 | SUCCEEDED | 3.53 | 2.82 | 0.70 | 0.001 / 0.001 | 1.0 / 0.0 / 0.0 | 0 | 325 | 0.00365 |
| hard_kill_during_tool_call | 5 | SUCCEEDED | 4.60 | 3.86 | 0.74 | 0.001 / 0.001 | 0.0 / 1.0 / 0.0 | 0 | 0 | 0.00000 |
| hard_kill_then_other_worker | 5 | SUCCEEDED | 7.99 | 7.26 | 0.73 | 2.791 / 3.237 | 0.0 / 1.0 / 0.0 | 0 | 0 | 0.00000 |
| lost_ack_on_publish | 5 | SUCCEEDED | 2.65 | - | - | - / - | 0.0 / 0.0 / 1.0 | 0 | 0 | 0.00000 |
| crash_after_publish_before_commit | 5 | SUCCEEDED | 2.38 | 1.62 | 0.76 | 0.001 / 0.001 | 0.0 / 0.0 / 1.0 | 0 | 0 | 0.00000 |
| transient_then_success | 5 | SUCCEEDED | 2.46 | - | - | - / - | 2.0 / 0.0 / 0.0 | 0 | 0 | 0.00000 |
| transient_exhausted | 5 | FAILED | 2.57 | - | - | - / - | 3.0 / 0.0 / 0.0 | 0 | 0 | 0.00000 |

Publication service over all Part 1 runs: 50 publish requests ({'created': 40, 'duplicate': 10}), 40 logical publications for 40 jobs, 0 duplicates.

Terminal reason of the exhausted-retries scenario: `step draft failed after 4/4 attempts; retries exhausted; last transient error: injected transient error (attempt 4, first 99 attempts fail)`

Column definitions: *outage* is the time from the crash to the restarted
worker reporting ready (0.7 s, almost all Python process start-up);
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
  as long as the baseline (1.66 s vs 1.64 s).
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
  expires. The job resumed 2.8 s (median; max 3.2 s) after `w2` was ready, i.e.
  TTL minus the time since `w1`'s last renewal. When the *same* worker name
  restarts, it expires its predecessor's leases at start-up and resumes in
  about 1 ms. The TTL is the knob: shorter detects loss faster but risks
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

## 2. Part 2 - an event-driven job lifecycle

Setup: two worker processes (`w1`, `w2`), lease TTL 4 s, sweeper every
0.25 s in each worker and in the API, 8 execution slots. `n = 30` trials per
main scenario (`python scripts/part2_lifecycle.py --n 30`). All scenarios run
against one database, and the invariants at the bottom are checked over the
whole run.

| Scenario | Result |
|---|---|
| 1. approval on time | 30/30 SUCCEEDED |
| 2. approval never arrives | 7/7 TIMED_OUT; reason `deadline exceeded while WAITING_EVENT` |
| 3. duplicate delivery (2 sequential + 3 concurrent copies per event) | 50 deliveries for 10 jobs: 10 applied, 40 reported as duplicate; 10 approval transitions; 10 publications |
| 4a. approval after cancellation | 7 events, outcome ['late'], final ['CANCELLED'] |
| 4b. approval after timeout | 7 events, outcome ['late'], final ['TIMED_OUT'] |
| 5. race: approval vs cancel (30 trials) | 10 x `approve=late, cancel=applied, first=rc, final=CANCELLED`<br>20 x `approve=applied, cancel=applied, first=ra, final=CANCELLED` |
| 5. race: cancel vs step completion (30 trials) | 18 x `cancel=applied, final=CANCELLED, draft_committed_before_cancel=False, steps_committed_after_cancel=0`<br>12 x `cancel=applied, final=CANCELLED, draft_committed_before_cancel=True, steps_committed_after_cancel=0` |
| 5. race: approval vs cancel vs deadline (15 trials) | 4 x `approve=late, cancel=applied, final=CANCELLED`<br>9 x `approve=applied, cancel=late, final=TIMED_OUT`<br>1 x `approve=applied, cancel=applied, final=CANCELLED`<br>1 x `approve=applied, cancel=late, final=SUCCEEDED` |
| 6. restart while waiting (all workers killed) | 5/5 kept WAITING_EVENT, approval_id and deadline; 5/5 SUCCEEDED after approval; a job whose deadline passed during the downtime became TIMED_OUT 0.845 s before the workers were restarted, i.e. while no worker was running |

| Latency | n | p50 (ms) | p95 (ms) | max (ms) |
|---|---:|---:|---:|---:|
| approval sent by client -> state transition committed | 30 | 0.89 | 1.04 | 13.26 |
| approval received -> next step (publish) started | 30 | 15.22 | 36.84 | 43.96 |
| deadline -> TIMED_OUT committed (waiting job) | 7 | 44.5 | 48.67 | 49.15 |
| cancel sent -> running step aborted (processing stopped) | 30 | 66.13 | 251.94 | 258.43 |
| cancel sent -> CANCELLED (waiting job) | 5 | 0.69 | 0.84 | 0.85 |

| Whole Part 2 run (all scenarios) | Value |
|---|---:|
| jobs | 177 |
| transitions | 724 |
| invalid transitions | 0 |
| transitions out of terminal state | 0 |
| jobs with more than one terminal transition | 0 |
| step results committed after terminal | 0 |
| late step results discarded | 11 |
| duplicate deliveries absorbed | 40 |
| succeeded jobs | 46 |
| logical publications | 46 |
| duplicate logical publications | 0 |
| events by outcome | {'applied': 183, 'late': 38} |
| jobs by status | {'CANCELLED': 107, 'SUCCEEDED': 46, 'TIMED_OUT': 24} |

### Findings

1. **Approval on time.** Every approved job continued and published. Applying
   an event is a single transaction inside the API request, so the state
   transition is committed about 1 ms after the client sends the event. The
   next step (`publish`) starts on a worker a few tens of ms later: the claim
   loop polls every 50 ms.
2. **No approval.** Waiting jobs time out at their deadline; the lag between
   `deadline_at` and the committed `TIMED_OUT` is bounded by the sweep
   interval (0.25 s). Waiting jobs held no execution slot the whole time.
3. **Duplicate delivery.** Each approval event was delivered five times (two
   sequential copies, then three concurrent ones). Exactly one delivery per
   event was applied; the others returned the original outcome with
   `duplicate: true`. One transition and one publication per job.
4. **Late events.** Approvals sent after cancellation or after the timeout were
   recorded as `late`; the terminal state did not change.
5. **Races.** The outcome always matches the documented rule (first committed
   transition wins; the deadline is judged by commit time; publish is not
   preemptible):
   * *approval vs cancel*: when the cancel committed first the approval was
     `late`; when the approval committed first the job went back to `RUNNING`
     and the cancel then still applied because `publish` had not been claimed
     yet. Both orders occur in the data.
   * *cancel vs step completion*: in some trials `draft` committed just before
     the cancel, in others the cancel came first and the `draft` result was
     discarded. In every trial the job ended `CANCELLED` and **no step result
     was committed after the cancellation**.
   * *approval + cancel at the deadline* (both fired 5 ms before
     `deadline_at`): events committed before the deadline were applied;
     events committed after it found the job `TIMED_OUT` and were `late`,
     because the API checks the deadline at commit time even if no sweeper has
     run yet. In most trials the approval won just before the deadline and
     moved the job to `RUNNING`, but the deadline passed before `publish` was
     claimed, so the job timed out without publishing. In one trial `publish`
     was claimed before the deadline: from that moment the job is in its commit
     phase, the deadline no longer preempts it, and it finished `SUCCEEDED`;
     the cancel committed after that and was `late`. All four outcome
     combinations follow the rule.
6. **Restart while waiting.** Both workers were killed while jobs waited.
   After restart the jobs were still `WAITING_EVENT` with the same
   `approval_id` and `deadline_at`, and approvals sent after the restart
   completed them. A job whose deadline passed while all workers were down was
   timed out by the API's sweeper while no worker was running (about 0.15 s
   after its deadline: the workers were restarted 1 s after the deadline and
   the job was already `TIMED_OUT` 0.85 s before that). In an earlier run,
   before the API had a sweeper, the same job timed out only 1.1 s after the
   workers came back; that is why the API sweeper was added.
7. **Cancellation.** A waiting job is cancelled within a millisecond. A running
   step stops a median 66 ms and at most 0.26 s after the cancel (p95
   0.25 s). The worker's sweeper checks for the status change every 0.25 s
   and cancels the local asyncio task; the lease is released and the late
   result, if any, is discarded. These timings were measured with the
   simulator, not a real provider. The current Anthropic adapter also cancels
   and drains the nested HTTP task before returning, including when a
   timeout occurs during the crash probe. Regression tests use an async
   provider double to verify local cleanup; actual remote computation or
   billing cannot be guaranteed to stop when the local request is cancelled.

**Cancellation boundaries.** New steps stop being launched at the moment the
`CANCELLED` transition commits. Cancellation is detected at the next sweep
(0.25 s nominal interval, with the heartbeat as a fallback); local cleanup
can take additional time. A late result is discarded by
the status/epoch check. Steps before `publish` have no external side effects,
so nothing needs compensation; `publish` is the commit point and cannot be
cancelled once claimed, so no publication ever needs to be retracted.

## 3. Part 3 - backpressure and fair scheduling

### Setup

This section reports a controlled nine-run experiment on macOS, using the
same machine and software environment for all three policies. Earlier
two-policy Windows measurements are preserved in
[results/part3](results/part3) but are not pooled with these data.
The additional capped FIFO control separates the contribution of the
scheduler from that of the tenant concurrency cap.

The measured harness revision, exact dependency versions and experiment
parameters are recorded in [the manifest](results/part3_controlled/params.json).
To reproduce the experiment without overwriting the published results:

```bash
python scripts/part3_load.py --seeds 1 2 3 --output-dir var/part3_reproduction
python scripts/analyze_part3.py --results-dir var/part3_reproduction
```

| Parameter | Value |
|---|---|
| Environment | macOS 26.4.1 (x86-64, 16 logical CPUs), Python 3.13.9, SQLite 3.50.4 |
| Resources (all policies) | 1 worker process, **4 execution slots** (global step limit) |
| Fair policy (`fair`) | weighted fair queuing on tenant virtual time, **per-tenant cap 3 slots**, aging 10 s, equal weights |
| FIFO baseline (`fifo`) | shared FIFO queue, no per-tenant concurrency cap |
| Matched-cap FIFO control (`fifo_capped`) | same FIFO scheduler, **per-tenant cap 3 slots** |
| Admission (all policies) | at most 120 unfinished jobs in total and 80 per tenant, else HTTP 429; no approval required for these jobs |
| Tenants | A (heavy), B, C |
| Job classes | `short`: 3 LLM steps of 1 s + 0.3 s tool; `long`: 3 LLM steps of 10 s + 1 s tool (nominal), plus `publish`. 70% short / 30% long |
| Time scale | 0.1, so LLM steps actually take approximately 0.1 s and 1 s. Reported latencies are real seconds |
| Deadlines | short 30 s, long 60 s (real), measured from submission |
| Nominal capacity | approximately 3.45 jobs/s (4 slots / mean work 1.16 slot-s per job, excluding fixed overhead) |
| Phases | **steady** 60 s at 70% of capacity (A 50%, B 25%, C 25% of arrivals); **burst** 30 s at 200% (A 80%, B 10%, C 10%); **recovery** 60 s at 40% (A 50%, B 25%, C 25%) |
| Runs | 3 seeds (1, 2, 3) × 3 policies; policy order rotates by seed. The same seeded arrivals, classes and simulated step latencies are replayed under each policy |
| Jobs | 426 / 423 / 475 submissions per seed; 1,324 per policy and 3,972 across all nine runs |

*Waiting time* is the sum over a job's steps of the time each step was runnable
but not running (`attempts.queue_wait_s`), i.e. queueing at every step
boundary, not only before the first step. Distributions are over succeeded
jobs pooled from the three seeds; `n` is the number of observations and the
p95 of each seed is listed separately to show variation between runs.
Overall throughput divides successful completions by the total observation
time (at least 150 s per seed, extended through the last job completion).
The contended window is seconds 60–105 (burst plus the first 15 s of
recovery); it does not imply that every tenant was continuously backlogged.

| Tenant/class | Policy | n | wait p50 (s) | wait p95 (s) | p95 per seed | wait max (s) | latency p95 (s) |
|---|---|---:|---:|---:|---|---:|---:|
| A/short | fair | 252 | 0.5 | 23.91 | 24.88, 21.15, 21.45 | 29.47 | 24.28 |
| A/short | fifo | 375 | 4.54 | 28.34 | 28.73, 28.31, 27.87 | 29.66 | 28.66 |
| A/short | fifo_capped | 345 | 2.77 | 28.65 | 24.85, 29.09, 27.67 | 29.53 | 29.0 |
| A/long | fair | 202 | 12.49 | 37.56 | 37.62, 36.67, 37.74 | 38.17 | 40.72 |
| A/long | fifo | 221 | 11.2 | 33.55 | 30.97, 27.42, 35.01 | 35.69 | 36.76 |
| A/long | fifo_capped | 220 | 13.19 | 34.05 | 34.06, 28.59, 34.48 | 35.23 | 37.28 |
| B/short | fair | 162 | 0.08 | 3.41 | 0.85, 1.79, 4.46 | 5.06 | 3.79 |
| B/short | fifo | 137 | 0.15 | 26.33 | 21.1, 27.89, 20.0 | 28.56 | 26.69 |
| B/short | fifo_capped | 149 | 0.96 | 23.79 | 22.92, 23.1, 29.17 | 29.42 | 24.17 |
| B/long | fair | 74 | 0.25 | 3.13 | 0.91, 1.35, 3.56 | 4.01 | 6.4 |
| B/long | fifo | 74 | 1.1 | 33.8 | 29.67, 19.19, 34.86 | 35.77 | 37.0 |
| B/long | fifo_capped | 74 | 1.13 | 32.23 | 18.58, 15.38, 32.8 | 33.41 | 35.21 |
| C/short | fair | 155 | 0.05 | 2.82 | 1.24, 1.39, 4.57 | 5.68 | 3.18 |
| C/short | fifo | 143 | 1.05 | 28.26 | 25.34, 28.56, 27.64 | 29.49 | 28.61 |
| C/short | fifo_capped | 152 | 0.87 | 23.69 | 22.98, 23.01, 25.88 | 27.66 | 24.04 |
| C/long | fair | 75 | 0.17 | 3.12 | 2.5, 1.72, 3.6 | 3.87 | 6.15 |
| C/long | fifo | 75 | 1.71 | 32.99 | 31.2, 26.72, 33.55 | 35.83 | 36.08 |
| C/long | fifo_capped | 75 | 1.12 | 30.76 | 20.44, 20.37, 31.48 | 32.92 | 33.87 |

| Policy | Tenant | submitted | rejected (429) | timed out (short/long) | succeeded | work share (all) | work share (contended window) |
|---|---|---:|---:|---|---:|---:|---:|
| fair | A | 858 | 248 | 156 (156/0) | 454 | 0.571 | 0.622 |
| fair | B | 236 | 0 | 0 (0/0) | 236 | 0.215 | 0.172 |
| fair | C | 230 | 0 | 0 (0/0) | 230 | 0.213 | 0.206 |
| fifo | A | 858 | 180 | 82 (82/0) | 596 | 0.598 | 0.759 |
| fifo | B | 236 | 0 | 25 (25/0) | 211 | 0.202 | 0.106 |
| fifo | C | 230 | 0 | 12 (12/0) | 218 | 0.2 | 0.135 |
| fifo_capped | A | 858 | 198 | 95 (95/0) | 565 | 0.594 | 0.73 |
| fifo_capped | B | 236 | 0 | 13 (13/0) | 223 | 0.204 | 0.117 |
| fifo_capped | C | 230 | 0 | 3 (3/0) | 227 | 0.202 | 0.153 |

| Policy | throughput steady | burst | recovery | overall (jobs/s) | max queue wait (s) | max oldest-queued age (s) | max runnable queue | max active steps | max active per tenant |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| fair | 2.333 | 1.833 | 1.839 | 2.024 | 38.17 | 14.54 | 86 | 4 | 3 |
| fifo | 2.328 | 1.567 | 2.561 | 2.255 | 35.83 | 9.0 | 113 | 4 | 4 |
| fifo_capped | 2.333 | 1.533 | 2.517 | 2.233 | 35.23 | 9.36 | 113 | 4 | 3 |

Fair vs. fifo_capped compares scheduling under identical limits. FIFO vs. fifo_capped compares the effect of the tenant limit. Wait percentiles describe successful jobs only; compare rejection and timeout counts as well.

![Queue length and active steps, seed 1](results/part3_controlled/figures/queue_active_over_time.png)

![Execution slots by tenant, seed 1](results/part3_controlled/figures/slots_by_tenant.png)

![Pooled p95 wait by tenant and class](results/part3_controlled/figures/p95_wait_by_tenant_class.png)

### Interpretation

* **Scheduling adds isolation beyond the cap.** Fair and capped FIFO use
  identical global and tenant limits. Relative to capped FIFO, fair scheduling
  reduces the pooled p95 queue wait for B/short from 23.79 s to 3.41 s
  (85.7%), B/long from 32.23 s to 3.13 s (90.3%), C/short from 23.69 s to
  2.82 s (88.1%), and C/long from 30.76 s to 3.12 s (89.9%). The direction
  holds for each of the three seeds in every light-tenant class. All 466
  light-tenant jobs succeed under fair scheduling; 16 expire with capped FIFO
  and 37 with uncapped FIFO. No light-tenant submission is rejected in any
  mode. Since the latency distributions exclude timed-out jobs, these outcome
  counts are necessary to interpret the percentiles.

* **The cap alone helps but does not solve head-of-line blocking.** Capped
  FIFO reduces light-tenant timeouts from 37 to 16 relative to uncapped FIFO.
  However, its pooled light-tenant p95 waits remain 23.69–32.23 s. The cap
  prevents A alone from occupying all slots; FIFO can still order eligible
  work from other tenants behind A's backlog as slots become available.

* **Protection comes at a cost to the heavy tenant.** Under fair scheduling,
  A completes 454 of 858 submissions versus 565 with capped FIFO and 596
  with uncapped FIFO. Fair reduces A's short-job p95 wait to 23.91 s
  (from 28.65 s with capped FIFO), but A's long-job p95 increases from 34.05 s
  to 37.56 s. Fair also rejects 248 of A's submissions and times out 156 of
  its admitted jobs, compared with 198 rejections and 95 timeouts under
  capped FIFO. All admission rejections occur in A; this is consistent with
  the tenant admission limit and skewed offered load.

* **Throughput trade-off.** Across all three seeds, fair completes 920 of
  1,324 submissions, capped FIFO completes 1,015, and uncapped FIFO 1,025.
  Overall throughput is 2.024, 2.233 and 2.255 successful jobs/s respectively.
  Fair is approximately 9.4% below the matched-cap FIFO control, while
  capped FIFO is approximately 1.0% below uncapped FIFO. Fair completes
  more jobs per second during the burst (1.833 vs. 1.533 for capped FIFO),
  but fewer during recovery (1.839 vs. 2.517). Thus fairness and total
  successful throughput are different objectives; the observed loss is not
  explained by the concurrency cap alone.

* **Work share vs. weights.** During seconds 60–105, A receives 62.2% of
  measured attempt execution time with fair scheduling, 73.0% with capped FIFO
  and 75.9% with uncapped FIFO. B and C together receive approximately 37.8%,
  27.0% and 24.1%, respectively. Equal weights target equal service opportunity
  among continuously backlogged eligible tenants, not equal realized shares
  regardless of demand or concurrency limits. A supplies most of the offered
  work, so these observed shares need not be one third each.

* **Bounded workload and overload.** The maximum observed concurrency is
  four active attempts in all modes; maximum per-tenant concurrency is three
  in both capped modes and four in uncapped FIFO. Maximum runnable queue sizes
  are 86 (fair), 113 (capped FIFO) and 113 (uncapped FIFO). All admitted jobs
  reach a terminal state in every run, with zero FAILED jobs; rejections and
  timeouts are expected overload outcomes rather than unhandled failures.
  All observed timeouts affect the short class with its 30 s deadline.

* **Starvation and limits of evidence.** The largest sampled age of the oldest
  runnable step is 14.54 s (fair), 9.36 s (capped FIFO), and 9.00 s (uncapped
  FIFO). These are finite-run observations, not a proof of starvation freedom
  under arbitrary sustained overload. Virtual-time accounting and priority
  aging are intended to prevent indefinite overtaking of eligible work;
  deadlines provide a terminal outcome instead of allowing an unbounded
  wait. The experiment demonstrates strong light-tenant isolation for this
  workload, not universal superiority or a production latency guarantee.

### Limitation: scheduling at step boundaries

Running steps are not preempted. A new short job may wait for a long step
to finish and incur additional waiting at later boundaries. The cap
prevents A from holding all four slots, and the matched-cap comparison
demonstrates the additional contribution of fair scheduling. Splitting
long calls into shorter steps could improve scheduling granularity;
cancelling and replaying an LLM call would incur additional work and
potential token cost. Deadline-aware ordering is another candidate for
further evaluation, especially for overloaded tenants. Only three seeds,
equal weights, simulated step latencies and one resource configuration
were studied; larger workloads and varied weights remain future work.

## 4. Real-model run (reported separately from the simulator)

`python scripts/real_llm_demo.py` runs the agent against the Anthropic API
(`HARNESS_LLM=anthropic`, model `claude-opus-5-5`, effort `low`, SDK retries
disabled so every physical call goes through the harness retry policy). Two
jobs with `require_approval=true`: the first draft is rejected with feedback,
the revision is approved and published. The second job is the same, but the
worker is killed while the `draft` request is in flight and restarted.

Model `claude-opus-5-5`, run 2026-12-22 18:45:56.

| Run | status | completion (s) | steps | LLM calls (not committed) | input / output tokens | cost (USD) |
|---|---|---:|---|---:|---|---:|
| normal | SUCCEEDED | 46.61 | 11 | 8 (0) | 8917 / 5061 | 0.13689 |
| crash_during_draft | SUCCEEDED | 49.39 | 11 | 9 (1) | 8934 / 5088 | 0.1375 |

The two jobs ran on separate stacks a few minutes apart, with the same model
and settings; the time shown is that of the first. The call lost in the crash
is counted, but its tokens and cost are unknown to the harness and are not
included.

## Answers to the assignment questions

**Where is job state stored?**
In one SQLite database (`var/harness.db`, WAL mode, `synchronous=FULL`).
`jobs` holds the status, the next step, retry/back-off timers, the deadline,
the lease (owner, expiry, fencing epoch) and the agent's working context;
`step_results` holds each committed step's output; `approvals`, `events`
(inbox), `outbox`, `transitions` (audit), `attempts` and `calls` complete the
picture. Workers keep nothing that is needed after a crash: an asyncio task
and its in-flight call are the only volatile state. The external publication
service keeps its own database (`var/pubsvc.db`).

**What happens if a failure occurs between a state update and publication of
the next event?**
Inside the harness this window does not exist: "the next event" is a row in
the same database (the job's `next_step` with `ready_at`, an approval request,
an outbox message), written in the same transaction as the state update. A
crash before `COMMIT` loses both, a crash after it keeps both. For messages
that leave the system (`approval.requested`, `job.finished`) the transactional
outbox is relayed at least once; a crash after delivery but before marking the
row as published causes a redelivery that the receiver drops by `msg_id`. For
the one external side effect inside a step (registering the publication) the
window is "service committed, harness did not": we reproduced it twice (lost
acknowledgment, crash after the call before the commit). The retry reuses the
idempotency key, so the service returns the existing publication.

**Which operations may be repeated, and how do you limit the consequences of
retries?**
Step bodies are at-least-once: a step whose worker died, whose lease expired
or which failed transiently runs again. Consequences are limited by:
persisting every committed step result (never re-run), idempotency keys on
the only external side effect (`pub-<job_id>`), upserts for local side
effects (the report), `event_id` / `msg_id` / `(tenant, Idempotency-Key)`
uniqueness for events, notifications and job creation, fencing epochs that
discard results of superseded attempts, bounded attempts per step (lost
attempts count, so a step that always crashes its worker cannot loop
forever), and step / token budgets per job. LLM calls that are repeated cost
tokens; we measure that cost (Part 1) and do not claim exactly-once for it.
The current implementation records confirmed token usage independently of
step commits, including replies that lead to retries. Budget checks also
cover approval requests and resumption. Prompt token estimates constrain
requested output lengths but can differ from provider tokenization; unknown
usage from lost responses cannot be recovered. The original measurements
remain unchanged; the strengthened budget rules are covered by regression
tests.

**How do you resolve races between cancellation, deadline expiry, and
completion?**
All of them are transactions serialized by SQLite's write lock and each
re-checks its preconditions, so the first committed transition wins and
later ones become no-ops with an explicit outcome (`late`, `stale`,
`rejected`, `discarded`). The deadline is compared with the commit time, so it
wins over anything committed after `deadline_at` even if the sweeper has not
run yet. The single exception is the publish commit phase: once `publish` is
claimed, neither cancellation nor the deadline preempts it, which removes the
need to compensate a publication. Part 2 scenario 5 shows the outcome
distributions of 75 forced races; in all of them the final state matches the
first committed transition and no terminal state changed.

**What ensures fairness, and what happens during sustained overload?**
Weighted fair queuing on tenant virtual time (service received / weight)
decides which eligible tenant gets the next free slot. The per-tenant
concurrency cap prevents one tenant from occupying every slot; priority aging
reduces starvation risk within a tenant, and an idle tenant re-enters at the
current virtual time rather than banking credit. Part 3 compares fair against
FIFO with the same cap: light-tenant p95 queue waits fall by approximately
86–90%, with lower overall throughput. This illustrates scheduler isolation
under the measured workload rather than a universal latency guarantee.

Under sustained overload, admission control rejects new jobs with HTTP 429
when either admission limit is reached. The current policy counts every
unfinished job, including jobs awaiting approval, while waiting jobs hold no
execution slot. Returning from approval cannot bypass either limit. Admitted
jobs that reach their deadline before publication is committed are subject
to timeout (the publish commit phase is not preempted). Part 3 reports both
rejections and expirations so that low observed wait percentiles cannot hide
unsuccessful work. Finite admission capacity bounds queue size; deadlines
bound how long ordinary admitted work can remain pending.


**Which guarantees come from your chosen infrastructure, and which do you
implement in application code?**
From SQLite: atomic, durable, serializable transactions (single writer), and
uniqueness constraints. Everything else is application code: leases and
redelivery, fencing, retry policies and error classification, durable timers
(back-off, deadlines) and their sweeper, event deduplication and correlation,
the race-resolution rule, the transactional outbox and its relay, idempotent
job creation, admission control, concurrency limits, fair scheduling and
aging, step and token budgets. The publication service's idempotency (its own
unique key) is what makes the publication exactly-once across the boundary.

## Limitations

* Single host: SQLite serializes writers. Multiple worker processes are
  supported on one machine; multi-node deployments need the PostgreSQL port
  (same schema, `SKIP LOCKED` claims).
* Scheduling only at step boundaries; a running 10 s step is never preempted.
* Lease-based failure detection is bounded below by the TTL when a different
  worker must take over; the same-name restart path is immediate.
* Failure scenarios and load use the LLM simulator; the real-model results are
  from a small number of runs and show cost and behaviour, not statistics.
* The publication service is a test double with an idempotency key; a real
  receiver without one would need a read-before-write reconciliation step.
* Load experiments run at a 0.1 time scale (see Part 3), so fixed overheads
  (a few ms per commit and HTTP call) weigh ~10 × more relative to step
  durations than they would at the nominal 1 s / 10 s step lengths.
