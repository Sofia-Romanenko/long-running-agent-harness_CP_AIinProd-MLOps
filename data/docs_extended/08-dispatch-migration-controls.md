# Dispatch migration control audit — Lumen

**Synthetic test document | Engineering controls | Q3 close**

The dispatch service depends on a jobs table that receives frequent writes from the work-order application. During the July 18 incident, a schema migration held an exclusive database lock for 64 minutes. Customers experienced a 71-minute dispatch outage, 1,920 delayed orders and 212 missed service windows, as reported in the existing postmortem.

A review of the deployment workflow found that the migration checklist did not require a production-sized rehearsal. The migration had been validated with a smaller test dataset, which could not reveal prolonged lock acquisition under the weekday workload. The team has subsequently introduced a lock timeout requirement for migrations.

The proposed pre-deployment rehearsal uses a sanitized database snapshot with representative table sizes, indexes and concurrent writes. The engineer running the rehearsal records the longest lock duration, the migration completion time and the rollback behavior. A release must have an explicit rollback plan if any observed lock duration exceeds the approved maintenance tolerance.

The snapshot rehearsal remains in progress and retains the October 30 target from the postmortem. The release manager should track evidence of completed rehearsals rather than infer that an updated checklist has already been applied to every deployment.

The intended benefit is to reduce the blast radius and recovery time of future schema changes. The audit makes no claim that migration-related outages have already been eliminated; this would require post-change monitoring in Q4.
