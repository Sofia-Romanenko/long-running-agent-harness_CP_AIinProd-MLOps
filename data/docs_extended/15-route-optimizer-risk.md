# Legacy route-optimizer operational risk

**Synthetic test document | Dispatch dependencies | Q4 planning**

The reliability roadmap lists the legacy route-optimizer service as an open ownership risk. Although the service supports dispatch planning, it is not identified as the root cause of the July 18 dispatch outage. That incident was caused by a database migration lock. The distinction matters when assigning responsibility and prioritizing remediation.

The proposed service inventory should document the optimizer's inputs, outputs, deployment location, known dependent systems and the teams currently able to operate it. The team should identify whether dispatch can continue with a simplified route plan when the optimizer is unavailable. Any fallback behavior must be verified before it is represented as a production capability.

A preliminary handover checklist includes access validation, alert routing, a deployment procedure and a recovery runbook. The backup owner needs to demonstrate that they can locate the relevant logs and distinguish an optimizer failure from a database or network problem. A named owner alone does not demonstrate operational readiness.

The roadmap team recommends evaluating replacement or consolidation options only after the current service dependency and ownership questions are resolved. An architectural change could create additional transition risk if the optimizer's behavior is not understood.

This document proposes an ownership and resiliency review; it does not report a new production incident or an approved retirement date. The risk remains open until the responsible team accepts it and demonstrates a working recovery procedure.
