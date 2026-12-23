# Long-running agent harness

An event-driven execution environment for a multi-step report-writing agent.
It persists job state and step results, survives worker crashes, waits for
external approval without holding an execution slot, enforces deadlines and
cancellation, deduplicates events and side effects, and schedules work fairly
across tenants under bounded concurrency and admission.

The measurements, answers to the assignment questions and the discussion of
the results are in [report/REPORT.md](report/REPORT.md).

## Contents

1. [Stack choice](#1-stack-choice)
2. [Architecture](#2-architecture)
3. [State model](#3-state-model)
4. [Events](#4-events)
5. [Retries, timeouts and error classes](#5-retries-timeouts-and-error-classes)
6. [Leases, recovery and fencing](#6-leases-recovery-and-fencing)
7. [Side effects and idempotency](#7-side-effects-and-idempotency)
8. [Deadlines, cancellation and races](#8-deadlines-cancellation-and-races)
9. [Workload control and scheduling](#9-workload-control-and-scheduling)
10. [Delivery settings](#10-delivery-settings)
11. [Setup and running](#11-setup-and-running)
12. [Reproducing the experiments](#12-reproducing-the-experiments)
13. [Automated checks](#13-automated-checks)
14. [Logs](#14-logs)
15. [Configuration reference](#15-configuration-reference)

## 1. Stack choice

**Option: "your choice" - a custom event-driven runtime in Python 3.13 on
SQLite (WAL, `synchronous=FULL`) as the single durable store**, with FastAPI
for the HTTP API and a separate FastAPI service with its own database as the
external publication system.

Why:

* **No dual write.** The database is at the same time the state store, the
  work queue (a runnable step is a row), the timer store (retry `ready_at`,
  `deadline_at`), the event inbox and the outbox. A step result, the job's next
  step and any outgoing message are committed in **one transaction**, so there
  is no window in which state is updated but the "next event" is not
  published, or the reverse. With a broker (e.g. FastStream + RabbitMQ) that
  window has to be closed with an outbox and consumer-side deduplication; here
  it does not exist by construction (we still use an outbox for messages to
  *external* systems, see section 7).
* **Every guarantee the assignment asks for is implemented explicitly and is
  inspectable**: leases, fencing tokens, bounded retries, redelivery,
  deduplication, deadlines and fair scheduling are ordinary SQL in
  [harness/store.py](harness/store.py) with an audit trail, rather than
  behaviour hidden inside a workflow engine. Fair scheduling across tenants is
  in particular hard to express on Temporal task queues or a broker queue, and
  is a single `ORDER BY` here.
* **Reproducible anywhere**: no containers or servers to install, which keeps
  the failure and load experiments easy to rerun.

How the runtime provides what a workflow engine would:

| Need | Mechanism |
|---|---|
| Durable state | `jobs`, `step_results`, `approvals`, `events` tables; every change is one `BEGIN IMMEDIATE` transaction with `synchronous=FULL` |
| Redelivery | a step is a **lease** (`lease_owner`, `lease_until`); a lease that is not renewed expires and the step becomes claimable again (at-least-once execution of step bodies) |
| Recovery | a restarted worker immediately expires the leases of its own previous incarnation; other workers reclaim expired leases after the TTL. No manual state edits |
| Exactly-once state transitions | conditional updates checked against the **lease epoch** (fencing token), job status, deadline and approval status inside the write transaction |
| Durable timers | retry back-off (`ready_at`) and deadlines (`deadline_at`) are columns; idempotent sweepers in the API and in every worker enforce them, so they survive restarts |
| Workload control | the claim transaction counts active leases globally and per tenant and refuses to exceed the limits; admission control counts all unfinished jobs |

Limits of the choice: SQLite serializes all writers on one host, so this is a
single-node design (multiple worker processes on one machine). The same schema
and queries port to PostgreSQL (`SELECT ... FOR UPDATE SKIP LOCKED` for claims)
for multi-node deployments. Throughput is bounded by the rate of write
transactions on one disk.

## 2. Architecture

```
          HTTP                          SQLite (var/harness.db, WAL)
 client ─────────► API (FastAPI) ───┐   ┌───────────────────────────────────────────┐
 (CLI / curl)     create / status   ├──►│ jobs  step_results  attempts  calls       │
                  events / cancel   │   │ events (inbox)  approvals  transitions    │
                  metrics, sweeper  │   │ outbox  tenants  step_cost  admissions    │
                                    │   │ reports  workers                          │
          worker process(es) ───────┘   └───────────────────────────────────────────┘
          ├─ claim loop      (fair / FIFO pick under global + per-tenant limits)
          ├─ step executor   (asyncio task per step, timeout, error classification)
          ├─ heartbeat       (lease renewal; aborts steps whose lease was lost)
          ├─ sweeper         (deadlines -> TIMED_OUT)
          └─ outbox relay ──────────────► publication service (FastAPI, var/pubsvc.db)
             step "publish" ─────────────►  POST /publications  (Idempotency-Key)
             LLM: simulator or Anthropic API     POST /notifications (dedup by msg_id)
```

| Module | Role |
|---|---|
| [harness/store.py](harness/store.py) | all state transitions: admission, claim, complete/fail/abort step, events, deadlines, recovery |
| [harness/worker.py](harness/worker.py) | worker process: claim loop, execution, heartbeat, sweeper, outbox relay |
| [harness/agent.py](harness/agent.py) | the agent: step bodies, the decision step, guardrails, call accounting, fault injection |
| [harness/llm.py](harness/llm.py) | LLM simulator and the real Anthropic client |
| [harness/api.py](harness/api.py) | HTTP API |
| [harness/pubsvc.py](harness/pubsvc.py) | test publication service (the external side effect) |
| [harness/db.py](harness/db.py) | schema and transaction helper |
| [harness/cli.py](harness/cli.py) | command-line client |

### The agent

The agent prepares a report from the documents in [data/docs](data/docs).

Two document collections are included, and a third can be imported from a public source:

| Corpus | Location | Documents | Words | Purpose |
|---|---|---:|---:|---|
| Baseline | `data/docs/` | 6 | 417 | Original fixture; unchanged for previously published experiments |
| Extended | `data/docs_extended/` | 30 | 6,269 | Six byte-identical baseline documents plus 24 explicitly labelled synthetic operations documents |
| GitLab Handbook | `var/corpora/gitlab/docs/` | 530 chunks from 120 source pages | 156,904 body words (164,577 including metadata) | Real corporate infrastructure documentation, imported from a pinned public source |

The synthetic extension elaborates the same Lumen scenario with incident
reviews, migration and certificate controls, operational risks, customer
communication, capacity, and reporting requirements. It introduces no claim
of newly measured production outcomes. The original fixture's provenance is
not independently verified. These are test inputs, not a training dataset.
The document tool ranks Markdown files by lexical term frequency, returns
at most `docs_per_retrieval` documents (default 4), and excludes previously
retrieved documents. The agent can choose up to two retrieval rounds; it does
not send the whole collection to the model.

For the real-domain demonstration, the [GitLab corpus specification](data/gitlab_corpus/README.md)
documents the source, selection, chunking, license and provenance manifest.
Import it without credentials using `python scripts/prepare_gitlab_corpus.py`;
the importer resolves the public main branch to an exact commit and records
its SHA. The measured snapshot is `e696ce2ed8feeff912d452ca279377acb6172437`;
pass this SHA via `--revision` to reproduce the experiment input.
The source excerpts remain local in the ignored `var/` directory, while the
import configuration and the experiment's source identifiers and checksums
make the input reproducible. The GitLab experiment uses a separate research
question about actual documented infrastructure procedures instead of the
Lumen scenario.

```
retrieve ─► extract ─► draft ─► decide ──call_tool──────────► retrieve (new query)
 (tool)      (LLM)      (LLM)    (LLM)  ──request_approval──► WAITING_EVENT ─granted─► publish ─► SUCCEEDED
                                        │                                  └rejected─► revise ─► decide
                                        └─complete──────────► publish
```

`decide` is the step where the model chooses the next action (call a tool,
request approval, complete). The harness bounds it: at most 2 retrieval rounds,
3 revisions, `max_steps` (default 12) committed steps and a `token_budget`
(default 40 000) per job; if the policy requires approval, a `complete` choice
is overridden to `request_approval`. Overrides are recorded in the step output.

The step budget includes the final publication step and is checked before
claiming work, scheduling a continuation, and resuming after approval. An
approval request cannot consume the last available step. The token budget
covers confirmed input and output tokens across all attempts, not only
committed step results. Each provider response updates `calls` and
`jobs.tokens_used` atomically; discarding or retrying a step does not refund
those tokens. Before an LLM call, the harness estimates prompt tokens and
limits output to the remaining budget. If the prompt cannot fit, no call is
made. When the reported usage exhausts the budget, no additional LLM step is
scheduled; a publication requiring no further LLM tokens may still complete
at the exact token limit. A real provider's tokenization may differ from the
estimate, and lost responses may have unknown usage. Therefore this is a
limit on confirmed usage and estimated requests, not a strict guarantee on
the provider's bill. The finite step and retry limits also bound additional
calls after a failure.

## 3. State model

Job status (`jobs.status`):

| From \ to | QUEUED | RUNNING | WAITING_EVENT | SUCCEEDED | FAILED | CANCELLED | TIMED_OUT |
|---|---|---|---|---|---|---|---|
| (new) | admit | | | | | | |
| QUEUED | | first step claimed | | | crash loop | cancel | deadline |
| RUNNING | | | approval requested | publish committed | permanent error / retries or budget exhausted | cancel | deadline |
| WAITING_EVENT | | approval granted / rejected | | | budget exhausted | cancel | deadline |

`SUCCEEDED`, `FAILED`, `CANCELLED`, `TIMED_OUT` are terminal: no transition
leaves them (enforced in `store._transition` and verified from the audit log).
`RUNNING` covers both "a step is executing" (an active lease) and "ready for
its next step" (no lease); `GET /jobs/{id}` shows `next_step` and
`active_step`. Jobs return to the scheduler at every step boundary.

Persisted between steps (in one transaction per step):

* `step_results(job_id, step_key, output)` - the result of each step instance,
  keyed `NNN-name` (e.g. `003-draft`); a committed step is never executed again;
* `jobs.context_json` - the agent's working memory (documents, facts, draft,
  feedback), `next_step`, `step_seq`, confirmed token usage across attempts;
* `attempts` - every execution attempt with worker, lease epoch, queue wait,
  outcome (`ok`, `transient`, `permanent`, `lost`, `aborted`, `discarded`,
  `released`) and error;
* `calls` - every physical LLM / tool / publication call (written before the
  call starts, so a call that dies with the worker is still visible);
* `transitions` - an append-only audit log of status changes with the event
  that caused them.

Job fields: `job_id`, `tenant_id`, `created_at`, `deadline_at` (creation +
`deadline_s`, default 600 s; covers queueing, execution and approval wait),
`priority` (default 0), `max_steps` (12), `token_budget` (40 000),
`job_class` (`standard`, `short`, `long`).

## 4. Events

Format (`POST /jobs/{job_id}/events` or `POST /events` with `job_id` in the body):

```jsonc
{
  "event_id": "c3a1e0d6-...",         // unique, chosen by the sender; the deduplication key
  "job_id":   "job_8f2c...",
  "type":     "approval.granted",     // approval.granted | approval.rejected | job.cancel
  "payload":  {"approval_id": "apr_8f2c..._1_ab12cd", "comment": "optional"}
}
```

`POST /jobs/{id}/cancel` is the same as a `job.cancel` event (an `event_id`
may be supplied; otherwise one is generated).

Processing rules (one transaction per event, in `store.submit_event`):

1. **Deduplication**: if `event_id` was seen before, nothing is applied; the
   original outcome is returned with `"duplicate": true` and the delivery
   count is incremented.
2. **Deadline first**: if the job's deadline has passed (and it is not in the
   publish commit phase) the job becomes `TIMED_OUT` before the event is
   considered, even if the sweeper has not run yet.
3. **Correlation**: an approval event must carry the `approval_id` of the
   job's *pending* approval request. Each request (each draft revision) gets a
   new `approval_id`.
4. Outcome, stored in `events.outcome` and returned:

| Outcome | When | Effect |
|---|---|---|
| `applied` | valid event in a valid state | transition committed |
| `duplicate` (flag) | `event_id` already processed | none |
| `late` | job already terminal | none - terminal state unchanged |
| `stale` | approval already granted / rejected / expired / superseded | none |
| `unknown_correlation` | `approval_id` does not belong to this job | none |
| `invalid_state` | approval while the job is not `WAITING_EVENT` | none |
| `rejected` (HTTP 409) | cancel during the publish commit phase | none - job finishes |
| `invalid` | missing `approval_id` / unknown type | none |

Outgoing messages (`approval.requested`, `job.finished`) are written to the
`outbox` table in the same transaction as the transition and relayed at least
once to the publication service's `/notifications`, which deduplicates by
`msg_id`.

## 5. Retries, timeouts and error classes

| Setting | Default | Notes |
|---|---|---|
| attempts per step | 4 (publish: 5) | includes the first attempt; lost attempts (worker died) count too, which bounds crash loops |
| back-off | 0.5 s × 2^(attempt-1), max 8 s | durable: stored as `ready_at` |
| step timeout | 30 s (publish: 3 × HTTP timeout, retrieve: 20 s) | `asyncio.wait_for` around the step body |
| HTTP timeout to the publication service | 2 s | a timeout is an *uncertain* outcome |

Transient (retried): timeouts, connection errors, HTTP 429 / 5xx, Anthropic
`RateLimitError` / `OverloadedError` / `InternalServerError` / timeouts,
malformed model JSON, a lost acknowledgment, unknown exceptions.
Permanent (job fails at once): HTTP 4xx other than 429, refusals, missing
credentials, invalid requests. When attempts are exhausted the job becomes
`FAILED` with a reason such as `step draft failed after 4/4 attempts; retries
exhausted; last transient error: ...`.

## 6. Leases, recovery and fencing

* Claiming a step sets `lease_owner`, `lease_until = now + 6 s` and increments
  `lease_epoch` (a fencing token). The heartbeat renews leases every 1 s.
* A worker that dies stops renewing. Its leases expire and any worker reclaims
  the step (attempt + 1; the lost attempt is marked `lost`).
* Worker names are unique per live process (`w1`, `w2`, ...). A restarted `w1`
  expires the leases of all previous `w1` incarnations at start-up, so
  recovery does not wait for the TTL.
* Every commit (`complete_step`, `fail_step`) checks the epoch, the status and
  the deadline. A zombie worker whose lease was taken over, or a step that
  finishes after cancellation or the deadline, is **discarded** (`attempts.outcome
  = discarded`) and changes nothing.
* The heartbeat and the sweeper notice when a job they execute has been
  cancelled / timed out and cancel the step's asyncio task (and with it the
  in-flight HTTP request), then release the lease.

## 7. Side effects and idempotency

| Operation | Repeatable? | How consequences are limited |
|---|---|---|
| LLM and tool calls | yes, may run more than once (a call in flight when a worker dies is repeated) | results are persisted per step; a committed step is never re-run; tokens of repeated calls are measured |
| saving the report (`reports` table) | yes | upsert keyed by `job_id` |
| registering the publication | yes, may be sent more than once | `Idempotency-Key: pub-<job_id>`; the service returns the existing publication for a repeated key (and 409 for the same key with different content) |
| notifications (outbox) | yes, at least once | receiver deduplicates by `msg_id` |
| job creation | yes | `(tenant_id, Idempotency-Key)` is unique; same key + same body returns the existing job (200), same key + different body is 409 |
| external events | yes | `event_id` primary key |

Lost acknowledgment: if the publication service commits but the response
never arrives (fault `drop_ack`, or a worker crash between the call and the
commit), the step fails with a transient error / its lease expires, the retry
sends the same idempotency key and receives `duplicate: true` with the original
`publication_id`. Logical publications per job stay at one.

**Guarantee statement.** Step bodies run *at least once*. State transitions and
step results are committed *exactly once* per step instance within the harness
database. The logical publication is *exactly once* per job at the boundary
"harness + publication service", because that service deduplicates by key. We
claim nothing stronger, e.g. LLM calls are not exactly-once.

## 8. Deadlines, cancellation and races

**Deadlines** are absolute (`deadline_at`) and include queue time, execution
and approval wait. They are enforced (a) by the sweeper (every 0.25 s, in
every worker and in the API process, so deadlines fire even while no worker
runs), (b) at
claim time (expired jobs are never claimed), (c) at every step commit and (d)
before applying any event. A result that arrives after the deadline is
discarded.

**Cancellation boundaries**:

* `QUEUED` / `WAITING_EVENT`: cancelled immediately; no step runs afterwards.
* `RUNNING`: the job becomes `CANCELLED` immediately; no new step is launched.
  The executing step is aborted when the worker notices (sweeper 0.25 s /
  heartbeat 1 s). The LLM adapter cancels and drains its nested HTTP request
  before the local step finishes, including when a step times out during the
  crash-injection probe. This is cooperative client-side cancellation: the
  remote provider may already have processed the call or may continue
  processing and bill for it. If a stale step result arrives anyway, it is
  discarded by the status/epoch check. Steps before `publish` have no
  publication side effects, so no publication needs compensation.
* **Publish is the commit point**: once the `publish` step has been claimed
  (`in_commit_phase = 1`), cancellation is rejected (409) and the deadline no
  longer preempts the job; the step's own bounded retries finish it. This
  avoids having to compensate (retract) a publication that may already exist.

**Race-resolution rule.** All transitions run in `BEGIN IMMEDIATE`
transactions, i.e. they are totally ordered, and each one re-checks its
preconditions. **The first committed transition wins**; every later
conflicting action observes the new state and becomes a no-op (`late`,
`stale`, `rejected`, or a `discarded` step result). Specifically:

* approval vs cancel: whichever commits first. If the approval wins, the
  cancel still applies unless `publish` has already been claimed;
* deadline vs anything: the deadline is checked against the commit timestamp,
  so an approval or step result committed after `deadline_at` loses;
* step completion vs cancel / deadline: if the cancel commits first the step
  result is discarded; if the step commits first, the cancel then stops the job
  before its next step;
* exception: nothing preempts the publish commit phase.

## 9. Workload control and scheduling

* **Global limit** `max_active_steps` (4) and **per-tenant limit**
  `max_active_per_tenant` (3) on concurrently executing steps, across all
  worker processes (counted from active leases inside the claim transaction).
* **Admission**: at most `max_queued_jobs` (200) unfinished jobs globally
  (`QUEUED`, `RUNNING`, and `WAITING_EVENT`) and `max_queued_per_tenant` (100).
  At either limit, new jobs receive **429** with `Retry-After`; duplicate
  creation requests still return the existing job. Every decision is
  recorded in `admissions`.
* Jobs in `WAITING_EVENT` hold no execution slot but retain their admission
  reservation. Approval or rejection can therefore resume a job without
  exceeding the admission limits. Only terminal transitions release its
  admission capacity. The load scenarios in Part 3 do not require approval.
* **Fair policy** (`policy=fair`): weighted fair queuing at step boundaries.
  Each tenant has a virtual time `vtime` = service received / weight. The next
  step goes to the eligible tenant (below its concurrency cap) with the lowest
  `vtime`; the expected step cost (EWMA per job class and step) is charged at
  claim and corrected with the measured duration at completion. A tenant that
  becomes active again starts at the current minimum `vtime` of backlogged
  tenants (no saved-up credit). Within a tenant: `priority + wait/aging_s`
  (aging, 10 s per priority level) then FIFO, so low-priority jobs cannot
  starve.
* **FIFO baseline** (`policy=fifo`): one shared queue ordered by the time a
  step became runnable; same global slots. The historical baseline has no
  per-tenant cap. The controlled experiment also includes `fifo_capped`,
  which uses the FIFO scheduler with the same per-tenant cap as fair scheduling.
* Scheduling happens only at step boundaries; running steps are never
  preempted (see the report for the consequences for short jobs).

## 10. Delivery settings

| Setting | Value | Meaning |
|---|---|---|
| step delivery | at least once via leases | redelivered after lease expiry (TTL 6 s) or immediately on same-name restart |
| lease renewal | every 1 s | 6 missed renewals before expiry |
| work polling | every 50 ms (10 ms in the load test) | claim loop |
| deadline sweep | every 0.25 s | |
| retries | 4 attempts, 0.5 s × 2^n back-off, max 8 s | per step |
| event delivery (inbound) | at least once from the sender's side; deduplicated by `event_id` | |
| outbox relay (outbound) | at least once, in order per relay pass, every 0.2 s | receiver deduplicates by `msg_id` |
| SQLite | WAL, `synchronous=FULL`, `busy_timeout=30 s` | a commit is durable before it is acknowledged |

## 11. Setup and running

Requirements: Python 3.13 (3.12+ works), Windows, Linux or macOS.

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    Linux/macOS: source .venv/bin/activate
pip install -r requirements.lock      # exact pins of all packages (requirements.txt = direct deps)
```

Start everything (API on :8080, publication service on :8081, two workers):

```bash
python scripts/run_stack.py --workers 2
```

Or the processes one by one:

```bash
uvicorn harness.pubsvc:app --port 8081
uvicorn harness.api:app --port 8080
python -m harness.worker --name w1
```

Use it:

```bash
python -m harness.cli create --tenant alice --key report-1 --approval
python -m harness.cli status <job_id>
python -m harness.cli approve <job_id> --event-id ev-1            # repeat it: duplicate, no effect
python -m harness.cli approve <job_id> --reject --comment "shorter"
python -m harness.cli cancel <job_id>
python -m harness.cli metrics

curl -X POST localhost:8080/jobs -H "Idempotency-Key: k1" -H "Content-Type: application/json" \
     -d '{"tenant_id": "alice", "require_approval": true}'
curl localhost:8080/jobs/<job_id>
curl -X POST localhost:8080/jobs/<job_id>/events -H "Content-Type: application/json" \
     -d '{"event_id": "e1", "type": "approval.granted", "payload": {"approval_id": "<approval_id>"}}'
curl localhost:8081/stats                                          # logical publications vs requests
```

API documentation: http://127.0.0.1:8080/docs.

**Real model.** Set `HARNESS_LLM=anthropic` (model `HARNESS_LLM_MODEL`,
default `claude-opus-5-5`) and provide credentials in your environment
(`ant auth login`, or `ANTHROPIC_API_KEY`). `scripts/run_stack.py` and
`scripts/real_llm_demo.py` also read a git-ignored `.env` (copy
`.env.example`); tests, experiments and separately started processes do not.
Keys are never stored in the repository. `python scripts/real_llm_demo.py` runs
a full job with a reject / revise / approve cycle and a crash in the middle of a
model call.

## 12. Reproducing the experiments

| Command | What it reproduces | Output |
|---|---|---|
| `python scripts/part1_recovery.py --reps 5 --output-dir var/reproduced` | crash between steps, crash during an LLM call, hard kill during a tool call (same-name restart and takeover by another worker), lost publication ack, crash after publishing before commit, transient errors recovered / exhausted | `var/reproduced/part1.json` |
| `python scripts/part2_lifecycle.py --n 30 --output-dir var/reproduced` | approval on time, approval missing (timeout), duplicate event delivery (sequential and concurrent), late events after cancel / timeout, races (approval vs cancel, cancel vs step completion, approval + cancel at the deadline), restart while waiting, cancellation stop time | `var/reproduced/part2.json` |
| `python scripts/part3_load.py --seeds 1 2 3 --output-dir var/part3_reproduction` | 3-phase load (steady / burst / recovery), 3 tenants, 2 job classes, fair, uncapped FIFO, and capped FIFO with identical job streams | `var/part3_reproduction/*.json` |
| `python scripts/analyze_part3.py --results-dir var/part3_reproduction` | tables and charts from the reproduced runs | `var/part3_reproduction/part3_tables.md`, `var/part3_reproduction/figures/*.png` |
| `python scripts/real_llm_demo.py --output-dir var/reproduced` | real-model run (needs credentials; billed by provider) | `var/reproduced/real_llm.json` |
| `python scripts/real_llm_demo.py --corpus extended --inspect-corpus` | preview the 30-document corpus manifest and first retrieval (no credentials or paid calls) | console |
| `python scripts/real_llm_demo.py --corpus extended --skip-crash --output-dir var/extended_corpus` | additional real-model run with the expanded corpus and the same default retrieval limit | `var/extended_corpus/real_llm.json` |
| `python scripts/prepare_gitlab_corpus.py` | resolve, download and chunk a public GitLab Handbook snapshot (no key or paid calls) | `var/corpora/gitlab/` |
| `python scripts/real_llm_demo.py --corpus gitlab --inspect-corpus` | validate source checksums and preview first retrieval with pinned source links (no paid calls) | console |
| `python scripts/real_llm_demo.py --corpus gitlab --skip-crash --output-dir var/gitlab_experiment` | additional real-model demonstration using GitLab documentation | `var/gitlab_experiment/real_llm.json` |

**Recovery, lifecycle and real-model reproduction.** The above commands
create separate result files without replacing the historical measurements.
Parts 1 and 2 explicitly use the simulator and do not call a paid model,
even if a real-model key or configuration is already present in the shell.
The real-model script uses Anthropic; provide `ANTHROPIC_API_KEY` via a local
environment variable or git-ignored `.env`. Never commit credentials.
All three scripts record the measured Git revision, OS, Python/SQLite and
dependency versions, along with their effective harness settings (not the
credential environment). They refuse to overwrite existing result files.
Generate tables for a reproduced dataset with:

```bash
python scripts/report_tables.py --results-dir var/reproduced
```

**Extended-corpus demonstration.** The extra experiment does not overwrite or
pool the original six-document results. Keep the default four documents per
retrieval to examine the effect of a larger candidate collection. To explore
a larger prompt independently, use `--docs-per-retrieval 6` with another fresh
output directory. Both configurations preserve the step and token budgets;
the actual number of documents depends on the decisions made by the model.
New real-model results record the corpus name, file-level SHA-256 hashes,
word and document counts, retrieval settings, actual selected document IDs,
the published report text on success, provider calls, confirmed token counts,
estimated costs and publication statistics. These supplementary demonstrations
are not a statistically controlled quality or performance benchmark.
The completed [extended-corpus result](report/results/extended_corpus/real_llm.json)
and [published report](report/results/extended_corpus/final_report.md) are
available separately from the baseline. The report explains the recovery of
the result export after the job had already completed successfully.

**Real corporate corpus demonstration.** One additional normal job on the
public GitLab Handbook completed with Claude Opus 5.5: 120 source pages,
530 chunks and 156,904 body words in the candidate collection; eight chunks
retrieved from seven distinct pages over two rounds. The run committed 11
steps, started eight LLM calls (all committed), succeeded in 75.78 s and
created exactly one logical publication. Recorded usage was 25,566 input
and 8,307 output tokens (33,873 total), with an estimated cost of $0.2684.
The report cites six retrieved source pages and distinguishes documented
policies from historical measurements, although it overgeneralizes regional
hosting and treats a suspected holiday-related forecast error as certain.

This is a real-domain generalization demonstration, not a controlled
comparison against the synthetic Lumen scenario. See the [raw measured
result](report/results/gitlab/real_llm.json), [published
report](report/results/gitlab/final_report.md), [evidence
review](report/results/gitlab/evidence_review.md) and [full
write-up](report/REPORT.md). The raw result includes the pinned source
revision and all source and chunk checksums; the upstream excerpts remain
outside Git.

**Controlled scheduling comparison.** `fair` and `fifo_capped` both have four
global slots and a three-slot tenant cap; their comparison isolates scheduling.
Comparing `fifo` (uncapped) with `fifo_capped` isolates the effect of the tenant
cap. Run all three policies on the same machine, using the same seeds and
environment. The default experiment uses the simulator (no API key or billing)
and takes at least 22.5 minutes for nine 150-second runs, plus startup and drain.
An interrupted run can be resumed with the same command and unchanged manifest;
use `--output-dir` to start a new experiment after changing parameters or code.

For a short smoke test that does not overwrite the full experiment:

```bash
python scripts/part3_load.py --seeds 1 --phase-scale 0.05 --output-dir var/part3_smoke
python scripts/analyze_part3.py --results-dir var/part3_smoke
```

The [report](report/REPORT.md) includes the complete controlled experiment:
all nine runs, [raw results and manifest](report/results/part3_controlled/),
tables and charts. With the same tenant cap, fair scheduling reduced the
pooled p95 queue wait for B/C by approximately 86–90% relative to capped FIFO,
while overall successful throughput was 9.4% lower. All 466 B/C jobs
succeeded in fair mode. The report discusses this trade-off and the effect of
the cap in isolation.

All primary measurements have been reproduced on macOS. For Parts 1, 2
and the real-model demonstration, see [reproduced results](report/results/reproduced/):
45 recovery trials, 177 lifecycle jobs, and two successful real-model jobs.
The real-model crash run repeated the lost draft request and did not
produce a duplicate publication. The historical Windows results are
preserved in `report/results/` (including `part3/`) and are not pooled with
the new measurements.
Use the reproduction directory above to avoid overwriting the published runs.
The analyzer rejects missing runs and mismatched manifests or input streams.
To regenerate the main report from the published results, run:

```bash
python scripts/report_tables.py --results-dir report/results/reproduced
python scripts/analyze_part3.py
python scripts/build_report.py
```

Each script starts its own processes on free ports with an isolated run
directory under `var/`, so they need nothing running beforehand.

Failures are injected per job through the `faults` field (accepted only when
`HARNESS_ALLOW_FAULTS=1`, the default for experiments; set it to 0 in
production):

```jsonc
{"crash": [{"step": "draft", "point": "during", "attempt": 1}],   // before | during | after_call | before_commit | after_commit
 "transient": {"draft": 2},       // first 2 attempts of draft fail with a transient error
 "permanent": {"extract": 1},
 "hang": {"retrieve": 1},          // exceeds the step timeout
 "drop_ack": [1]}                  // publish attempt 1: service commits, response withheld
```

A crash applies to every instance of its step (a job that retrieves twice also
drafts twice); add `"step_key": "003-draft"` to limit it to one instance.

A crash is `os._exit(137)` inside the worker: no cleanup code runs. The
experiment scripts additionally hard-kill workers from outside
(`TerminateProcess` / `SIGKILL`).

## 13. Automated checks

```bash
pytest -q
```

* [tests/test_store.py](tests/test_store.py) (fast, in-process): idempotent
  creation incl. 12 concurrent creates with one key, admission rejection,
  event deduplication and correlation, stale approvals after a revision,
  cancellation in `QUEUED` / `WAITING_EVENT` / `RUNNING`, commit-phase cancel
  rejection, terminal-state finality, deadlines in the queue / while waiting /
  at commit, lease expiry with fencing, bounded crash loops, transient retries
  and permanent errors, same-name restart recovery, global and per-tenant
  concurrency limits, admission reservations during approvals, waiting jobs
  holding no slot, fair vs FIFO order, aging, and step and token budget
  enforcement across approval, retry, and recovery.
* [tests/test_llm.py](tests/test_llm.py): preflight token budget checks,
  simulator output limits, and cancellation/timeout cleanup of the production
  LLM adapter using a network-free asynchronous provider double.
* [tests/test_integration.py](tests/test_integration.py) (real processes):
  crash between steps, crash during an LLM call, lost acknowledgment, crash
  after publishing, confirmed token accounting after a crash before step
  commit, preflight rejection of an insufficient token budget, exhausted
  retries, restart while waiting, cancelling a running step.

## 14. Logs

JSON lines on stderr and in `var/logs/<process>.jsonl` (or the run directory
of an experiment). Each record carries `job_id`, `tenant_id`, `step`
(`NNN-name`), `attempt`, `worker_id` and, for events, `event_id`:

```json
{"ts": 1796817514.67, "level": "INFO", "proc": "worker-w1", "msg": "step started", "worker_id": "w1/b76f22c6",
 "job_id": "job_1a97ea61e2e34e28", "tenant_id": "alice", "step": "009-publish", "attempt": 1, "max_attempts": 5}
```

The `transitions`, `attempts`, `events` and `calls` tables are the durable
audit trail behind the logs; `GET /jobs/{id}` returns all of them for a job.

## 15. Configuration reference

All settings live in [harness/config.py](harness/config.py) and can be set
with environment variables `HARNESS_<NAME>` (e.g. `HARNESS_POLICY=fifo`).

| Name | Default | |
|---|---|---|
| `db_path` | `var/harness.db` | |
| `lease_ttl_s` / `heartbeat_s` | 6 / 1 | |
| `poll_s` / `sweep_s` | 0.05 / 0.25 | |
| `max_active_steps` / `max_active_per_tenant` | 4 / 3 | 0 = no per-tenant cap |
| `max_queued_jobs` / `max_queued_per_tenant` | 200 / 100 | unfinished-job admission limits, including pending approvals |
| `policy` | `fair` | `fair` or `fifo` |
| `aging_s` | 10 | seconds of waiting per +1 priority |
| `tenant_weights` | | e.g. `alice=2,bob=1` |
| `default_deadline_s` / `default_priority` | 600 / 0 | |
| `default_max_steps` / `default_token_budget` | 12 / 40000 | |
| `retry_max_attempts` / `retry_initial_backoff_s` / `retry_multiplier` / `retry_max_backoff_s` / `retry_timeout_s` | 4 / 0.5 / 2 / 8 / 30 | |
| `llm` / `llm_model` | `sim` / `claude-opus-5-5` | |
| `time_scale` | 1.0 | multiplies simulated latencies |
| `pubsvc_url` / `publish_timeout_s` | `http://127.0.0.1:8081` / 2 | |
| `allow_faults` | true | accept fault plans |
