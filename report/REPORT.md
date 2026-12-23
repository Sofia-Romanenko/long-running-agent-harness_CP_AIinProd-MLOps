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

| Scenario | n | final status | completion median (s) | completion minus outage (s) | outage: crash -> restarted worker ready (s) | ready -> job resumed: median / max (ms) | repeated LLM / tool / publish calls per job | duplicate logical publications | extra LLM tokens per job (est.) | extra cost per job, Opus 5.5 prices (USD) |
|---|---:|---|---:|---:|---:|---|---|---:|---:|---:|
| baseline | 5 | SUCCEEDED | 1.52 | - | - | - / - | 0.0 / 0.0 / 0.0 | 0 | 0 | 0.00000 |
| crash_between_steps | 5 | SUCCEEDED | 1.90 | 1.58 | 0.32 | 0.455 / 0.686 | 0.0 / 0.0 / 0.0 | 0 | 0 | 0.00000 |
| crash_during_llm_call | 5 | SUCCEEDED | 3.15 | 2.83 | 0.32 | 0.496 / 0.618 | 1.0 / 0.0 / 0.0 | 0 | 325 | 0.00365 |
| hard_kill_during_tool_call | 5 | SUCCEEDED | 4.28 | 3.96 | 0.32 | 0.445 / 0.480 | 0.0 / 1.0 / 0.0 | 0 | 0 | 0.00000 |
| hard_kill_then_other_worker | 5 | SUCCEEDED | 7.61 | 7.29 | 0.32 | 3171.556 / 3630.262 | 0.0 / 1.0 / 0.0 | 0 | 0 | 0.00000 |
| lost_ack_on_publish | 5 | SUCCEEDED | 2.65 | - | - | - / - | 0.0 / 0.0 / 1.0 | 0 | 0 | 0.00000 |
| crash_after_publish_before_commit | 5 | SUCCEEDED | 1.97 | 1.65 | 0.32 | 0.477 / 0.505 | 0.0 / 0.0 / 1.0 | 0 | 0 | 0.00000 |
| transient_then_success | 5 | SUCCEEDED | 2.29 | - | - | - / - | 2.0 / 0.0 / 0.0 | 0 | 0 | 0.00000 |
| transient_exhausted | 5 | FAILED | 2.44 | - | - | - / - | 3.0 / 0.0 / 0.0 | 0 | 0 | 0.00000 |

Publication service over all Part 1 runs: 50 publish requests ({'created': 40, 'duplicate': 10}), 40 logical publications for 40 jobs, 0 duplicates.

Terminal reason of the exhausted-retries scenario: `step draft failed after 4/4 attempts; retries exhausted; last transient error: injected transient error (attempt 4, first 99 attempts fail)`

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

## 2. Part 2 - an event-driven job lifecycle

Setup: two worker processes (`w1`, `w2`), lease TTL 4 s, sweeper every
0.25 s in each worker and in the API, 8 execution slots. `n = 30` trials per
main scenario (`python scripts/part2_lifecycle.py --n 30`). All scenarios run
against one database. The reproduced run records 177 jobs and 694 transitions.

| Scenario | Result |
|---|---|
| 1. approval on time | 30/30 SUCCEEDED |
| 2. approval never arrives | 7/7 TIMED_OUT; reason `deadline exceeded while WAITING_EVENT` |
| 3. duplicate delivery (2 sequential + 3 concurrent copies per event) | 50 deliveries for 10 jobs: 10 applied, 40 reported as duplicate; 10 approval transitions; 10 publications |
| 4a. approval after cancellation | 7 events, outcome ['late'], final ['CANCELLED'] |
| 4b. approval after timeout | 7 events, outcome ['late'], final ['TIMED_OUT'] |
| 5. race: approval vs cancel (30 trials) | 29 x `approve=late, cancel=applied, first=rc, final=CANCELLED`<br>1 x `approve=applied, cancel=applied, first=ra, final=CANCELLED` |
| 5. race: cancel vs step completion (30 trials) | 18 x `cancel=applied, final=CANCELLED, draft_committed_before_cancel=False, steps_committed_after_cancel=0`<br>12 x `cancel=applied, final=CANCELLED, draft_committed_before_cancel=True, steps_committed_after_cancel=0` |
| 5. race: approval vs cancel vs deadline (15 trials) | 14 x `approve=late, cancel=late, final=TIMED_OUT`<br>1 x `approve=late, cancel=applied, final=CANCELLED` |
| 6. restart while waiting (all workers killed) | 5/5 kept WAITING_EVENT, approval_id and deadline; 5/5 SUCCEEDED after approval; a job whose deadline passed during the downtime became TIMED_OUT 0.824 s before the workers were restarted, i.e. while no worker was running |

| Latency | n | p50 (ms) | p95 (ms) | max (ms) |
|---|---:|---:|---:|---:|
| approval sent by client -> recorded transition timestamp | 30 | 2.02 | 3.1 | 5.64 |
| approval received -> next step (publish) started | 30 | 14.1 | 36.87 | 46.89 |
| deadline -> recorded TIMED_OUT transition (waiting job) | 7 | 184.66 | 193.31 | 194.36 |
| cancel sent -> running step aborted (processing stopped) | 30 | 81.97 | 119.53 | 253.26 |
| cancel sent -> CANCELLED (waiting job) | 5 | 1.35 | 2.52 | 2.8 |

| Whole Part 2 run (all scenarios) | Value |
|---|---:|
| jobs | 177 |
| transitions | 694 |
| invalid transitions | 0 |
| transitions out of terminal state | 0 |
| jobs with more than one terminal transition | 0 |
| step results committed after terminal | 0 |
| late step results discarded | 11 |
| duplicate deliveries absorbed | 40 |
| succeeded jobs | 45 |
| logical publications | 45 |
| duplicate logical publications | 0 |
| events by outcome | {'applied': 149, 'late': 72} |
| jobs by status | {'CANCELLED': 103, 'SUCCEEDED': 45, 'TIMED_OUT': 29} |

### Findings

1. **Approval on time.** All 30 approved jobs continued and published.
   Applying the event and changing the job state are one durable transaction.
   Measured from client send to the recorded transition timestamp, p50 is
   2.02 ms and p95 is 3.10 ms. The next step starts p50 14.10 ms / p95
   36.87 ms after the recorded event receipt, consistent with the 50 ms
   claim polling interval. The event and transition use the same logical
   timestamp within the transaction. The first metric is a practical
   client-side proxy, not a separate measurement of server receive-to-commit
   latency: it includes local transport and scheduling overhead up to the
   transaction timestamp and does not include subsequent commit overhead.

2. **No approval.** All seven waiting jobs time out. The observed deadline-to-
   transition lag has p50 184.66 ms, p95 193.31 ms, and max 194.36 ms,
   less than the nominal 250 ms sweep interval in this run. Waiting jobs
   release their execution slot while retaining an admission reservation.

3. **Duplicate delivery.** Each approval was delivered five times
   (two sequential copies, then three concurrent copies). Only one
   transition was applied per event; 40 duplicates were absorbed for 10
   jobs. Each of the 10 jobs produced exactly one publication.

4. **Late events.** Seven approvals after cancellation and seven after
   timeout were all recorded as late. None changed the respective
   terminal state.

5. **Races.** In 75 forced trials, all observed outcomes are consistent
   with the documented transaction-order rule.
   * Approval vs. cancel: 29 cancellations won before approval; in one
     trial approval committed first, then cancellation still applied before
     the publish commit phase. All 30 jobs ended CANCELLED.
   * Cancel vs. step completion: 18 drafts did not commit before cancellation
     and 12 did; no step result committed after cancellation.
   * Approval and cancel fired near the deadline: 14 jobs had already
     expired when the events were processed, so both events were late; one
     cancellation applied before expiry and the approval was late. No
     publish-at-deadline success was observed in this reproduction.
     Different race outcomes can occur depending on timing; the earlier
     Windows run demonstrated a successful non-preemptible publication
     when it was claimed before the deadline. The outcomes are not pooled.

6. **Restart while waiting.** Both workers were hard-killed while jobs waited.
   All five retained their WAITING_EVENT status, original approval ID and
   deadline, then completed after approval. Another deliberately short-
   deadline job became TIMED_OUT 0.824 s before the workers restarted,
   demonstrating that the API sweeper enforces deadlines without a worker.

7. **Cancellation.** Waiting cancellation took p50 1.35 ms / p95 2.52 ms
   from client send to recorded terminal transition. In 30 running-step
   cancellations, processing stopped after p50 81.97 ms / p95 119.53 ms
   (maximum 253.26 ms). The worker observes cancellation via the sweeper
   (250 ms nominal interval) or heartbeat, then aborts the local task.
   These are simulator measurements; provider-side cancellation and billing
   are not guaranteed. The Anthropic adapter cancels and drains its nested
   HTTP task before returning, including timeout/cancellation during the
   crash probe, as verified using a network-free async provider double.

Across all 177 jobs, 45 succeeded and produced 45 logical publications.
There were zero duplicate logical publications, invalid transitions,
transitions out of terminal states, repeated terminal transitions or step
results committed after the terminal timestamp. Eleven late step results
were discarded.

**Cancellation boundaries.** New steps stop being launched when the
CANCELLED transition becomes durable. Local cleanup may take additional
time; stale results are discarded by the status/epoch check. Steps before
publish have no publication side effects, so no publication needs
compensation. Once publish is claimed, cancellation and deadline expiry
do not preempt the commit phase; bounded publish retries remain in force.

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

The reproduced experiment uses the Anthropic API
(`HARNESS_LLM=anthropic`, model `claude-opus-5-5`, effort `low`,
SDK retries disabled so every physical call goes through the harness
retry policy). It ran two jobs requiring external approval:
the initial draft was rejected with feedback, the revision was approved,
and the report was published. In the second job, the worker was also
terminated during the first draft request and restarted. The approval
events are scripted reviewer actions for reproducibility.

Reproduction command (requires locally configured credentials; provider
charges apply):

```bash
python scripts/real_llm_demo.py --model claude-opus-5-5 --output-dir var/reproduced
```

Model `claude-opus-5-5`, run 2026-12-23 01:15:48.

| Run | status | completion (s) | steps | LLM calls (not committed) | input / output tokens | estimated cost for recorded usage (USD) |
|---|---|---:|---|---:|---|---:|
| normal | SUCCEEDED | 49.08 | 11 | 8 (0) | 8980 / 5403 | 0.14398 |
| crash_during_draft | SUCCEEDED | 47.75 | 11 | 9 (1) | 8830 / 5000 | 0.13532 |

Both jobs succeeded under revision `0c769f4` on macOS. In both runs,
the model chose an additional retrieval round before requesting approval;
eleven steps committed. The normal run took 49.08 s and used eight LLM
calls. The crash run took 47.75 s and started nine calls, one of which
was lost and repeated (draft attempt 1 marked lost, attempt 2 committed).
The earlier extract result was not repeated. The publication service
registered exactly two publications for the two jobs with no duplicates.

The recorded input/output counts are 8,980 / 5,403 tokens for the normal
job and 8,830 / 5,000 for the crash job. The harness estimates $0.14398
and $0.13532 respectively for the recorded usage ($0.27930 combined).
The lost request has unknown provider-side usage: its local zero-token
record is not evidence that no tokens were consumed or billed. These
values use the configured price schedule, not a provider invoice.

The crash run happened to finish faster than the normal run; with one run
per condition and variable model outputs and network latency, this is not
evidence that a crash improves performance or reduces cost. The experiment
demonstrates recovery and idempotent publication with a real provider,
not a statistically robust performance comparison.

### Supplementary experiment: expanded document corpus

The original six Markdown documents (417 words) remain unchanged in
`data/docs/`. The optional `data/docs_extended/` fixture contains 30
documents (6,269 words): the byte-identical originals plus 24 labelled
synthetic documents about the same operations scenario. Each new document
contains 200–500 words. The extension adds detail on the existing incidents,
capacity, controls and risks without claiming new observed production results.

Use the following commands to inspect the corpus and run one additional
provider-backed job, preserving the historical results:

```bash
python scripts/real_llm_demo.py --corpus extended --inspect-corpus
python scripts/real_llm_demo.py --corpus extended --skip-crash --output-dir var/extended_corpus
```

The preview requires no API key. The second command requires locally
configured Anthropic credentials and incurs provider charges. It keeps the
default four documents per retrieval, maximum two retrieval rounds, 12-step
budget and 40,000 confirmed-token budget. It records file hashes, the retrieved
document IDs, model decisions, published report, completion time, confirmed
input/output tokens, estimated cost and publication statistics. A separate
run with `--docs-per-retrieval 6` may explore a larger prompt, but changes the
retrieval configuration as well as the candidate collection.

#### Observed result

One additional job completed successfully with the real Anthropic model on
revision `2648a25` using the extended collection. The initial draft was
rejected, the revision was approved, and exactly one logical publication was
registered. The model chose to request approval after its first retrieval
round rather than use the optional second round.

| Metric | Baseline normal (6 documents) | Extended normal (30 documents) |
|---|---:|---:|
| Status | SUCCEEDED | SUCCEEDED |
| Retrieval rounds | 2 | 1 |
| Distinct retrieved documents | 6 | 4 |
| Committed steps | 11 | 7 |
| LLM calls | 8 | 5 |
| Uncommitted LLM calls | 0 | 0 |
| Completion time (s) | 49.08 | 41.16 |
| Input tokens | 8,980 | 7,840 |
| Output tokens | 5,403 | 4,466 |
| Total confirmed tokens | 14,383 | 12,306 |
| Estimated recorded cost (USD) | 0.14398 | 0.12068 |

The larger pool contains 15.0 times as many words, but the model retrieved
four documents instead of six because it chose one rather than two rounds.
The extended run used fewer calls and tokens and finished sooner; with one
normal job per condition, different model decisions and variable provider
latency, this is **not** evidence that increasing the corpus improves latency,
cost, retrieval quality or report quality. The job remained within the step
and confirmed token budgets.

The selected documents were `25-incident-severity-guide.md`,
`07-incident-timeline.md`, `08-dispatch-migration-controls.md`, and
`22-cloud-spend-review.md`. The approved report included incident findings,
remediation actions and a Q4 risks section. It flagged an apparent difference
between the migration testing and cloud-spend accounts; this is a possible
ambiguity for review, not a proven contradiction (the rehearsal could have
used a smaller dataset). The revised Markdown report has 281 whitespace-
delimited tokens, so the reviewer's request to keep it under 250 words was
not enforced as a hard application constraint.

The JSON export initially failed after publication because the public API
represents document context as IDs rather than objects. The completed job,
confirmed calls, approval history, saved report and publication record were
recovered from the two durable SQLite databases without repeating any paid
calls. The export logic now reads IDs from committed retrieval step outputs,
and a regression test covers both the API and persisted context formats.
For new runs the pre-run metadata is saved in the isolated run directory.
The recovery manifest explicitly identifies metadata reconstructed at export.

Evidence: [recovered raw result](results/extended_corpus/real_llm.json),
[published report](results/extended_corpus/final_report.md), and
[generated measurements](results/extended_corpus/real_llm_tables.md).
The original real-model and simulated measurements were not replaced.


### Generalization experiment: public GitLab Handbook

A third scenario uses the real GitLab Handbook's public infrastructure
documentation instead of the fictional Lumen scenario. The
[source specification](../data/gitlab_corpus/README.md) defines the selection,
normalization and deterministic chunking method. The imported snapshot
`e696ce2ed8feeff912d452ca279377acb6172437` contained 175 eligible source pages;
120 were selected, yielding 530 chunks with 156,904 body words and 164,577
words including source metadata. The complete source and chunk checksums
are retained in the raw result. The earlier fixtures and measurements are
unchanged.

Reproduce the exact input and inspect retrieval without provider calls:

```bash
python scripts/prepare_gitlab_corpus.py --revision e696ce2ed8feeff912d452ca279377acb6172437
python scripts/real_llm_demo.py --corpus gitlab --inspect-corpus
```

Run the additional provider-backed job after configuring Anthropic credentials
(provider charges apply; use a fresh output directory):

```bash
python scripts/real_llm_demo.py --model claude-opus-5-5 --corpus gitlab --skip-crash --output-dir var/gitlab_experiment
```

#### Observed result

On 23 December 2026, the normal job completed successfully on revision
`1294f73`. The real model chose another retrieval because the first draft
did not cover change management. The automated reviewer rejected the next
draft with feedback, the revision was approved, and publication succeeded.
The run used the same maximum of four chunks per retrieval, two retrieval
rounds, 12 steps and 40,000 confirmed tokens.

| Metric | Baseline normal | Extended normal | GitLab normal |
|---|---:|---:|---:|
| Candidate documents / chunks | 6 | 30 | 530 |
| Candidate source pages | 6 | 30 | 120 |
| Corpus words (body for GitLab) | 417 | 6,269 | 156,904 |
| Status | SUCCEEDED | SUCCEEDED | SUCCEEDED |
| Retrieval rounds | 2 | 1 | 2 |
| Distinct retrieved documents / chunks | 6 | 4 | 8 |
| Committed steps | 11 | 7 | 11 |
| LLM calls (uncommitted) | 8 (0) | 5 (0) | 8 (0) |
| Completion time (s) | 49.08 | 41.16 | 75.78 |
| Input tokens | 8,980 | 7,840 | 25,566 |
| Output tokens | 5,403 | 4,466 | 8,307 |
| Total confirmed tokens | 14,383 | 12,306 | 33,873 |
| Estimated recorded cost (USD) | 0.14398 | 0.12068 | 0.26840 |

The GitLab pool has about 25 times as many body words as the extended
synthetic pool, but the model retrieved only eight chunks from seven source
pages; the full corpus was never sent to the model. The real-domain job
committed all eight LLM calls, created exactly one logical publication,
and delivered one notification, with zero duplicate publications.

#### Evidence quality and limitations

The published report distinguishes documented procedures from measured
historical examples, including the 99.95% availability target (not achieved
availability) and the historical Redis capacity-planning case. All six
unique cited page URLs match the retrieved evidence. A manual source check
found two overstatements: the architecture page describes GitLab.com's core
infrastructure as *primarily* hosted in GCP us-east1, not exclusively; the
capacity-planning page identifies holiday data as a suspected explanation
for the missed forecast, not an established cause. The report's wording is
preserved as published rather than edited after the experiment. See the
[evidence review](results/gitlab/evidence_review.md) for precise caveats.

The 350-word reviewer preference is not a hard publication constraint; the
final report contains 348 alphanumeric-bearing whitespace tokens after
omitting Markdown link destinations (365 raw whitespace tokens). The
reviewer is scripted, not an independent human quality evaluator. The
Handbook is not complete incident telemetry and the run cannot establish
that GitLab's procedures are followed or effective.

The three runs show the harness can execute on larger and real-world input,
not that the collection size alone caused a change in cost, time or quality.
The topic, evidence, chunk size and model decisions differ, and there is
one measured normal job per condition. Costs are local estimates based on
confirmed token usage, not provider invoices. No new crash experiment was
performed on the GitLab corpus; the original recovery results remain the
evidence for crash handling.

Evidence: [raw measured result with full provenance](results/gitlab/real_llm.json),
[published report](results/gitlab/final_report.md),
[generated measurements](results/gitlab/real_llm_tables.md) and
[manual evidence review](results/gitlab/evidence_review.md).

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
usage from lost responses cannot be recovered. The strengthened budget rules are covered by regression
tests; Parts 1, 2 and 4 have also been reproduced after these fixes.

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
