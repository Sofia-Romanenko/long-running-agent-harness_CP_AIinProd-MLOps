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
