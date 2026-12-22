## 2. Part 2 - an event-driven job lifecycle

Setup: two worker processes (`w1`, `w2`), lease TTL 4 s, sweeper every
0.25 s in each worker and in the API, 8 execution slots. `n = 30` trials per
main scenario (`python scripts/part2_lifecycle.py --n 30`). All scenarios run
against one database, and the invariants at the bottom are checked over the
whole run.

{{part2_tables}}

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
