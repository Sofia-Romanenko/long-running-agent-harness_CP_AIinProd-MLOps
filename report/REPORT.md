# Report: long-running agent tasks and an event-driven harness

Design and setup are described in the [README](../README.md). This report
holds the measurements, their interpretation and the stated limitations.
All raw data is in [report/results](results); every table below is generated
from it (`scripts/report_tables.py`, `scripts/analyze_part3.py`,
`scripts/build_report.py`).

## 0. Environment and method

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

The tables and figures in this section are the historical two-policy
measurements from the Windows environment described above. They compare two
configurations that differ in both scheduling and per-tenant concurrency.
Consequently, they cannot establish the independent contribution of weighted
fair scheduling. The updated runner adds a third configuration, capped FIFO
(`fifo_capped`), with the same three-slot tenant cap as fair scheduling.
The following commands run and analyze all three configurations on one machine:

```bash
python scripts/part3_load.py --seeds 1 2 3
python scripts/analyze_part3.py
```

The new results will be saved in `report/results/part3_controlled/`.
No measurements from this controlled comparison are claimed here until all
nine runs have been completed. The historical data remains unchanged.

| Parameter | Value |
|---|---|
| Resources (both policies) | 1 worker process, **4 execution slots** (global step limit) |
| Fair policy | weighted fair queuing on tenant virtual time, **per-tenant cap 3 slots**, aging 10 s, equal weights |
| FIFO baseline | one shared queue ordered by the time a step became runnable, no per-tenant cap |
| Admission (both) | at most 120 queued/running jobs in total and 80 per tenant, else HTTP 429 |
| Tenants | A (heavy), B, C |
| Job classes | `short`: 3 LLM steps of 1 s + 0.3 s tool; `long`: 3 LLM steps of 10 s + 1 s tool (nominal), plus `publish`. 70 % short / 30 % long |
| Time scale | 0.1, so steps really take ~0.1 s and ~1 s. All times below are real seconds; multiply by 10 for the nominal durations |
| Deadlines | short 30 s, long 60 s (real), measured from submission |
| Capacity | ≈ 3.45 jobs/s (4 slots / mean work 1.16 slot-s per job) |
| Phases | **steady** 60 s at 70 % of capacity (A 50 %, B 25 %, C 25 % of arrivals); **burst** 30 s at 200 % (A 80 %, B 10 %, C 10 %); **recovery** 60 s at 40 % (A 50 %, B 25 %, C 25 %) |
| Runs | 3 seeds (1, 2, 3) × 2 policies. Each seed replays the **identical** job stream (Poisson arrivals, classes, and per-job seeded latencies) under both policies |
| Jobs | 426 / 423 / 475 submitted per seed, 1 324 per policy |

*Waiting time* is the sum over a job's steps of the time each step was runnable
but not running (`attempts.queue_wait_s`), i.e. queueing at every step
boundary, not only before the first step. Distributions are over succeeded
jobs pooled from the three seeds; `n` is the number of observations and the
p95 of each seed is listed separately to show run-to-run spread.

| Tenant/class | Policy | n | wait p50 (s) | wait p95 (s) | p95 per seed | wait max (s) | latency p95 (s) |
|---|---|---:|---:|---:|---|---:|---:|
| A/short | fair | 252 | 0.68 | 25.75 | 27.37, 23.94, 24.0 | 29.52 | 26.17 |
| A/short | fifo | 334 | 3.31 | 28.24 | 26.89, 28.77, 25.85 | 29.47 | 28.66 |
| A/long | fair | 196 | 13.37 | 40.0 | 40.41, 36.24, 39.98 | 41.71 | 43.1 |
| A/long | fifo | 216 | 12.08 | 33.65 | 32.91, 29.55, 35.01 | 36.13 | 36.72 |
| B/short | fair | 162 | 0.1 | 4.3 | 1.09, 2.87, 5.45 | 6.32 | 4.7 |
| B/short | fifo | 132 | 0.39 | 25.44 | 23.29, 26.51, 21.12 | 29.23 | 25.84 |
| B/long | fair | 74 | 0.36 | 3.73 | 1.4, 1.96, 3.91 | 4.23 | 6.93 |
| B/long | fifo | 74 | 1.77 | 34.29 | 31.75, 21.69, 35.23 | 35.42 | 37.53 |
| C/short | fair | 155 | 0.11 | 2.71 | 1.34, 1.15, 5.28 | 7.17 | 3.09 |
| C/short | fifo | 133 | 1.19 | 26.69 | 25.55, 26.44, 27.46 | 29.38 | 27.1 |
| C/long | fair | 75 | 0.17 | 3.64 | 2.64, 1.28, 4.71 | 5.32 | 6.82 |
| C/long | fifo | 75 | 3.37 | 33.26 | 32.57, 29.29, 33.72 | 36.45 | 36.32 |

| Policy | Tenant | submitted | rejected (429) | timed out (short/long) | succeeded | work share (all) | work share (contended window) |
|---|---|---:|---:|---|---:|---:|---:|
| fair | A | 858 | 252 | 158 (158/0) | 448 | 0.563 | 0.604 |
| fair | B | 236 | 0 | 0 (0/0) | 236 | 0.22 | 0.181 |
| fair | C | 230 | 0 | 0 (0/0) | 230 | 0.217 | 0.215 |
| fifo | A | 858 | 190 | 118 (118/0) | 550 | 0.592 | 0.749 |
| fifo | B | 236 | 0 | 30 (30/0) | 206 | 0.205 | 0.112 |
| fifo | C | 230 | 0 | 22 (22/0) | 208 | 0.203 | 0.14 |

| Policy | throughput steady | burst | recovery | overall (jobs/s) | max queue wait (s) | max oldest-queued age (s) | max runnable queue | max active steps | max active per tenant |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| fair | 2.322 | 1.778 | 1.844 | 2.01 | 41.71 | 15.71 | 85 | 4 | 3 |
| fifo | 2.328 | 1.444 | 2.283 | 2.12 | 36.45 | 9.24 | 115 | 4 | 4 |

![Queue length and active steps](figures/queue_active_over_time.png)

![Execution slots by tenant](figures/slots_by_tenant.png)

![p95 wait by tenant and class](figures/p95_wait_by_tenant_class.png)

### Interpretation

* **Isolation of the light tenants is the main effect.** Under FIFO, B's and
  C's jobs queue behind A's burst: p95 waits of 25-34 s for both classes, and
  52 of their short jobs missed the 30 s deadline. Under the fair policy their
  p95 waits are 2.7-4.3 s in every seed and none of their jobs timed out or was
  rejected. Their median wait (0.1-0.4 s) is barely affected by the burst.
* **The heavy tenant pays for it.** A's short jobs wait a little less
  (the policy also interleaves A's own short and long steps), but A's long jobs
  wait longer (p95 40 s vs 34 s), A gets more 429s (252 vs 190: under fair
  scheduling its backlog drains more slowly, so it reaches its 80-job
  admission limit sooner) and more of its short jobs expire in the queue (158
  vs 118). All rejections in both policies hit only A: the per-tenant
  admission limit stops one tenant from filling the shared queue.
* **Throughput costs about 5 %** (2.01 vs 2.12 completed jobs/s overall;
  burst 1.78 vs 1.44, recovery 1.84 vs 2.28). A plausible contributor is the per-tenant cap,
  visible in the slots chart: when only A has work (about 100-125 s) only 3
  of 4 slots are busy. The cap prevents A alone from occupying all slots; a work-conserving alternative (let A use the 4th slot
  when no one else is waiting, preempting nothing) would recover most of the
  throughput but give back some of the latency guarantee, because a new
  B/C step could then wait for one of A's steps to finish.
* **Work share vs weights.** Weights are equal, so the fair target while all
  tenants are backlogged is 1/3 each. In the contended window (burst start +
  45 s) A still received 60 % of the service because B and C did not have
  enough demand to use their third: weighted fair queuing is max-min fair,
  so capacity the light tenants leave unused goes to A. Under FIFO A took 75 %
  of that window, and B and C got only what was left after A's backlog.
* **Starvation.** The oldest runnable step was never older than 15.7 s (fair)
  / 9.2 s (FIFO), and the longest total waits are bounded by the deadlines
  (41.7 s / 36.5 s). Nobody starves indefinitely in either policy: FIFO cannot
  starve by construction, and the fair policy charges virtual time to whoever
  is served, so a backlogged tenant always becomes the minimum again. A's
  higher oldest-queued age under fair scheduling is the intended effect: its
  steps are the ones that wait. Within a tenant, aging bounds how long a
  low-priority job can be overtaken (unit test
  `test_aging_lets_low_priority_job_overtake`).
* **Bounded workload.** The global limit of 4 and the per-tenant limit of 3
  were never exceeded (max observed overlap of attempt intervals: 4 / 3 under
  fair; FIFO has no per-tenant cap and reached 4). The queue peaked at 85
  (fair) / 115 (FIFO) runnable steps and drained after the burst in both
  cases.
* **Overload policy.** Sustained overload is turned into explicit, observable
  outcomes: 429 with `Retry-After` at admission, and `TIMED_OUT` for admitted
  jobs whose deadline passes while queued. Neither policy looks at deadlines
  when ordering, so short jobs (30 s deadline) of the overloaded tenant are
  the ones that expire; the long jobs' 60 s deadline was never reached.
  Deadline-aware ordering (earliest deadline first within a tenant) or
  rejecting jobs that cannot meet their deadline at admission would turn some
  of these expirations into immediate rejections.

### Limitation: scheduling at step boundaries

Steps are not preempted. A short job that arrives when all slots run long
steps waits for the first of those steps to finish: up to one long step
(1 s here, 10 s nominal) even under the fair policy, plus the same wait
again at each later step boundary if the slots are still busy. The per-tenant
cap prevents A from holding all four slots. Both the cap and the scheduling
policy may contribute to the observed lower waits for B and C.
Shorter steps (splitting long LLM calls, streaming) would make the policy
finer-grained; preemption would require cancelling and repeating an LLM call,
which costs tokens.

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
decides which tenant gets the next free slot; a per-tenant concurrency cap
keeps one tenant from occupying every slot; aging inside a tenant prevents
priority starvation; an idle tenant re-enters at the current virtual time so
it cannot bank credit. Under sustained overload the queues grow until
admission control rejects new jobs with 429 (`max_queued_per_tenant` first
hits the heavy tenant, `max_queued_jobs` hits everyone). The current admission
policy counts every unfinished job, including jobs awaiting approval, while
execution slots remain available to other work. Returning from approval
cannot bypass either limit. This policy was hardened after the original
measurements, which used jobs that did not require approval in Part 3.
Admitted jobs whose
deadline passes in the queue end as `TIMED_OUT`. Bounded queues keep waiting
time bounded; the cost is rejected and expired work, which Part 3 counts.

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
