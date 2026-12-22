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
