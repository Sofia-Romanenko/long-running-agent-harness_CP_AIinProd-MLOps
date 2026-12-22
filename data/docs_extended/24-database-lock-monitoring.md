# Database lock monitoring proposal

**Synthetic test document | Database operations | Q4 planning**

The July dispatch outage was traced to an exclusive lock on the jobs table during a schema migration. The lock persisted for 64 minutes, while the total recorded service disruption was 71 minutes. The postmortem requires a migration lock timeout and a production-sized rehearsal to reduce the likelihood of recurrence.

The database team proposes adding explicit dashboard indicators for lock wait duration, blocked writes, long-running transactions and migration activity. Individual indicators should link to the relevant database and operation category. During an incident, this information would help the responder identify whether the bottleneck is a blocked transaction or a different resource constraint.

A release should include an estimate of expected lock behavior and a clear threshold for aborting a migration. The threshold must be reviewed against the requirements of the affected workflow rather than determined solely by whether a staging migration succeeds. The team proposes validating the abort procedure using a sanitized rehearsal environment.

Lock-monitoring alerts should be routed to an engineer capable of investigating or rolling back the affected operation. The alert should identify the service and the observation that triggered it without including sensitive SQL parameter values or customer records.

No new production lock incident is claimed in this document. The proposed monitoring and release practices provide a concrete follow-up to the Q3 postmortem, and their effectiveness should be measured after the migration rehearsal work is complete.
