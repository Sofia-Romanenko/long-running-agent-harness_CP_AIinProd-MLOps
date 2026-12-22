# Release readiness checklist review

**Synthetic test document | Platform engineering | Q4 planning**

The release readiness review follows the July dispatch migration incident, whose postmortem identified missing production-sized testing and a missing lock timeout. The updated migration rules address these specific findings, but deployment teams still need a consistent process for demonstrating that the controls have been applied before a release.

The proposed readiness record includes the change identifier, affected services, database migration plan, test evidence, rollback procedure and named release owner. Changes touching a critical database table require a rehearsal that reflects typical production volume and concurrent activity. The review should record actual observed lock behavior rather than merely whether a rehearsal command completed.

For dependency changes, the checklist also records expiry dates, version compatibility and any planned maintenance window. Certificate rotation and service endpoint updates must have an owner responsible for confirming the dependent integration remains operational. Tests should include both successful and unsuccessful connection attempts.

The service delivery team recommends that customer-facing maintenance notifications specify the affected regions and expected impact in plain language. The status-page initiative is still planned, so the existing communication channels remain necessary until that work is complete.

The checklist is not a substitute for an incident response process. Its purpose is to reduce preventable release failures and make recovery actions easier to execute under time pressure. Completion and effectiveness should be tracked separately during the next quarterly review.
