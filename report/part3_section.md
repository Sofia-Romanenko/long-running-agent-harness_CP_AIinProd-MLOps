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

{{part3_tables}}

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
