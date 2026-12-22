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
