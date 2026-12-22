# Q3 Reliability Review: Lumen Field-Service Platform

## Summary
Q3 had 14 incidents (2 SEV-1, 5 SEV-2, 7 SEV-3) and 3 hours 41 minutes of customer-facing downtime. Both SEV-1s stemmed from control gaps. Q4 monitoring must confirm any improvement.

## Key Findings
- **July 18 dispatch outage:** A schema migration, tested only on a smaller dataset, locked the dispatch jobs table for 64 minutes. This lock occurred within a 71-minute outage. As a result, 1,920 orders were delayed and 212 service windows were missed.
- **September 2 billing export:** A certificate expired, and its alert went to an inactive mailbox. The 48-minute incident delayed invoices, but billing records stayed intact. It is not classified as data loss.
- **Remediation:** Migration lock timeouts are in place. Production-sized rehearsal targets October 30.
- **Cloud spend:** Q3 spend was USD 412,000, 6% over plan. Most of the overspend was attributed to July rehearsal compute, which conflicts with the dispatch audit.

## Recommended Actions
1. Complete rehearsals by October 30, recording longest lock, completion time and rollback behavior. Require rollback plans when locks exceed tolerance.
2. Track Q4 targets: no SEV-1 over 30 minutes, and mean time to recover below 35 minutes.
3. Complete all incident-record fields. Track closure separately from follow-up actions.
4. Reconcile monitoring timestamps with the register. Do not estimate downtime where evidence is incomplete.
5. Resolve the rehearsal-spend discrepancy and assign spending ownership.
6. Consider baseline-only one-year reservations (estimated 18% saving, not approved or realized).

## Risks for Q4
- Migration outages may recur if rehearsals slip.
- Faster detection may mask unchanged recovery times.
- Unreconciled timestamps could distort downtime reporting.
- Reservations sized to temporary peaks would waste spend.
