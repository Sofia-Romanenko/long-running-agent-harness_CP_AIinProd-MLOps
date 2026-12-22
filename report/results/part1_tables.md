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
