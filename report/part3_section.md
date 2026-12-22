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

{{part3_controlled_tables}}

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
