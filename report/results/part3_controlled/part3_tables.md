| Tenant/class | Policy | n | wait p50 (s) | wait p95 (s) | p95 per seed | wait max (s) | latency p95 (s) |
|---|---|---:|---:|---:|---|---:|---:|
| A/short | fair | 252 | 0.5 | 23.91 | 24.88, 21.15, 21.45 | 29.47 | 24.28 |
| A/short | fifo | 375 | 4.54 | 28.34 | 28.73, 28.31, 27.87 | 29.66 | 28.66 |
| A/short | fifo_capped | 345 | 2.77 | 28.65 | 24.85, 29.09, 27.67 | 29.53 | 29.0 |
| A/long | fair | 202 | 12.49 | 37.56 | 37.62, 36.67, 37.74 | 38.17 | 40.72 |
| A/long | fifo | 221 | 11.2 | 33.55 | 30.97, 27.42, 35.01 | 35.69 | 36.76 |
| A/long | fifo_capped | 220 | 13.19 | 34.05 | 34.06, 28.59, 34.48 | 35.23 | 37.28 |
| B/short | fair | 162 | 0.08 | 3.41 | 0.85, 1.79, 4.46 | 5.06 | 3.79 |
| B/short | fifo | 137 | 0.15 | 26.33 | 21.1, 27.89, 20.0 | 28.56 | 26.69 |
| B/short | fifo_capped | 149 | 0.96 | 23.79 | 22.92, 23.1, 29.17 | 29.42 | 24.17 |
| B/long | fair | 74 | 0.25 | 3.13 | 0.91, 1.35, 3.56 | 4.01 | 6.4 |
| B/long | fifo | 74 | 1.1 | 33.8 | 29.67, 19.19, 34.86 | 35.77 | 37.0 |
| B/long | fifo_capped | 74 | 1.13 | 32.23 | 18.58, 15.38, 32.8 | 33.41 | 35.21 |
| C/short | fair | 155 | 0.05 | 2.82 | 1.24, 1.39, 4.57 | 5.68 | 3.18 |
| C/short | fifo | 143 | 1.05 | 28.26 | 25.34, 28.56, 27.64 | 29.49 | 28.61 |
| C/short | fifo_capped | 152 | 0.87 | 23.69 | 22.98, 23.01, 25.88 | 27.66 | 24.04 |
| C/long | fair | 75 | 0.17 | 3.12 | 2.5, 1.72, 3.6 | 3.87 | 6.15 |
| C/long | fifo | 75 | 1.71 | 32.99 | 31.2, 26.72, 33.55 | 35.83 | 36.08 |
| C/long | fifo_capped | 75 | 1.12 | 30.76 | 20.44, 20.37, 31.48 | 32.92 | 33.87 |

| Policy | Tenant | submitted | rejected (429) | timed out (short/long) | succeeded | work share (all) | work share (contended window) |
|---|---|---:|---:|---|---:|---:|---:|
| fair | A | 858 | 248 | 156 (156/0) | 454 | 0.571 | 0.622 |
| fair | B | 236 | 0 | 0 (0/0) | 236 | 0.215 | 0.172 |
| fair | C | 230 | 0 | 0 (0/0) | 230 | 0.213 | 0.206 |
| fifo | A | 858 | 180 | 82 (82/0) | 596 | 0.598 | 0.759 |
| fifo | B | 236 | 0 | 25 (25/0) | 211 | 0.202 | 0.106 |
| fifo | C | 230 | 0 | 12 (12/0) | 218 | 0.2 | 0.135 |
| fifo_capped | A | 858 | 198 | 95 (95/0) | 565 | 0.594 | 0.73 |
| fifo_capped | B | 236 | 0 | 13 (13/0) | 223 | 0.204 | 0.117 |
| fifo_capped | C | 230 | 0 | 3 (3/0) | 227 | 0.202 | 0.153 |

| Policy | throughput steady | burst | recovery | overall (jobs/s) | max queue wait (s) | max oldest-queued age (s) | max runnable queue | max active steps | max active per tenant |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| fair | 2.333 | 1.833 | 1.839 | 2.024 | 38.17 | 14.54 | 86 | 4 | 3 |
| fifo | 2.328 | 1.567 | 2.561 | 2.255 | 35.83 | 9.0 | 113 | 4 | 4 |
| fifo_capped | 2.333 | 1.533 | 2.517 | 2.233 | 35.23 | 9.36 | 113 | 4 | 3 |

Fair vs. fifo_capped compares scheduling under identical limits. FIFO vs. fifo_capped compares the effect of the tenant limit. Wait percentiles describe successful jobs only; compare rejection and timeout counts as well.
