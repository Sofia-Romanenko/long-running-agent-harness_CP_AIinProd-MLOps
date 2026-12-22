# Q3 incident timeline and reporting reconciliation — Lumen

**Synthetic test document | Operations review | Reporting period: Q3**

The reliability team reviewed the event timeline for the 14 production incidents already recorded in the Q3 incident summary. The register contains two SEV-1, five SEV-2 and seven SEV-3 events. Total customer-facing downtime was 3 hours 41 minutes. This document supplements the summary; it does not add incidents or downtime.

For the July 18 dispatch outage, investigation found that a database migration acquired an exclusive lock during a busy working period and prevented technicians from receiving work orders. The 71-minute customer-facing incident includes detection, investigation and service restoration, whereas the 64-minute lock duration describes only the underlying database condition. These measurements must not be added together.

The September 2 billing export failure had a different cause: a service certificate expired and the alert was routed to an inactive mailbox. The incident lasted 48 minutes; invoices were delayed but billing records remained intact. The team reports this as an availability and process-control issue, not a data-loss event.

For the remaining incidents, the review recommends consistent recording of first detection, mitigation, recovery and customer notification. Owners should reconcile monitoring timestamps with the incident register before publishing the next quarterly summary. The review does not estimate additional downtime where evidence is incomplete.

Q4 success should be assessed against the leadership targets of no SEV-1 longer than 30 minutes and mean time to recover below 35 minutes. A shorter detection time alone would not demonstrate faster recovery.
