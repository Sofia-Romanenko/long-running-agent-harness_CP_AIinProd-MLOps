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
