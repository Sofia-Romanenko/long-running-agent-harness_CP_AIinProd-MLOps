# On-call coverage and escalation review

**Synthetic test document | Reliability program | Q4 planning**

The roadmap identifies a billing-team on-call rotation with a bus factor of two. It also notes that the legacy route-optimizer service lacks an assigned owner following a team reorganization. These gaps are operational risks because an alert may reach the duty engineer without reaching a person who has the permissions and knowledge needed to resolve it.

The proposed coverage register maps each production service to a primary team, backup team, escalation contact and operational runbook. The register should be verified before an engineer joins the on-call rotation and whenever responsibility changes. Services with no confirmed owner should be flagged for management review instead of being assigned to a generic mailing list.

The billing certificate incident shows why ownership needs to be maintained over time. An alert routed to an obsolete mailbox cannot protect the service even if it is generated reliably. The paging system should therefore include tests for routing, acknowledgement and escalation to a backup responder.

The program proposes a monthly tabletop exercise covering one billing dependency and one dispatch dependency. Participants will practice locating the relevant runbook, identifying the correct owner and escalating a blocked remediation. The exercise should not deliberately interrupt the production system.

The Q4 reliability targets remain those in the approved roadmap: no SEV-1 longer than 30 minutes and mean recovery under 35 minutes. Coverage improvements are proposed contributors to these targets, not a quantified guarantee of attainment.
