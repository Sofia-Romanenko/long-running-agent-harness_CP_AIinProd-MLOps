# Reporting read replica utilization review

**Synthetic test document | Database engineering | Q3 close**

The capacity report states that a read replica absorbed 40 percent of reporting traffic after August 1. The replica is intended to separate analytical queries from the primary database that supports operational work. This document discusses evaluation and does not infer a 40 percent reduction in primary CPU or an equivalent increase in total platform capacity.

The proposed monitoring distinguishes successful reporting reads on the replica, reporting requests redirected to the primary and replication lag. For reports that depend on the latest operational records, excessive replication lag may result in stale conclusions even if the query itself succeeds. The acceptable lag depends on the report's data freshness requirements.

Database engineers recommend tracking each report request by source endpoint and query category. This allows the team to estimate which analytic workloads shift away from the primary and whether new reporting demand offsets some of the improvement. The operational dashboard should retain separate indicators for dispatch write performance and reporting read performance.

The July migration outage also demonstrates that a replica cannot independently solve all database reliability problems. Schema changes and locking behavior may affect multiple parts of the system, so the rehearsal and lock-timeout controls remain essential.

The next review should measure the impact on primary load, reporting latency and data freshness across ordinary weekday traffic and scheduled reporting periods. The current report establishes the observed traffic share, not a measured improvement for every database metric.
