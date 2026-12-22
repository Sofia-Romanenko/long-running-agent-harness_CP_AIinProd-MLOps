## 2. Part 2 - an event-driven job lifecycle

Setup: two worker processes (`w1`, `w2`), lease TTL 4 s, sweeper every
0.25 s in each worker and in the API, 8 execution slots. `n = 30` trials per
main scenario (`python scripts/part2_lifecycle.py --n 30`). All scenarios run
against one database. The reproduced run records 177 jobs and 694 transitions.

{{part2_tables}}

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
