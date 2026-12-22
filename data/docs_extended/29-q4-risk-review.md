# Q4 reliability risk review and mitigation priorities

**Synthetic test document | Leadership review | Lumen**

The roadmap identifies planned work on regional dispatch failover, automated certificate rotation and a public status page. It also explicitly records a billing on-call bus factor of two and an unowned route-optimizer service. The risk review organizes these items by the customer workflows that could be affected if progress slips.

For dispatch, the approved multi-region failover design may reduce the impact of a regional interruption after implementation and testing. The migration rehearsal remains important because a database release failure differs from loss of one region. The roadmap should track readiness for both failure categories.

For billing, the certificate inventory and renewal controls address the cause of the September 2 incident. Automated rotation could reduce manual renewal risk, but exceptions may continue to require explicit ownership. Limited team coverage remains a separate escalation risk even after monitoring is improved.

Customer operations should track the planned status page alongside support ticket trends and maintenance notification quality. The new page addresses customer visibility; it should not be scored as a direct reduction in incident count or downtime without supporting data.

Leadership targets for Q4 remain no SEV-1 longer than 30 minutes and mean time to recover under 35 minutes. The review recommends monthly status reporting with evidence for completed actions, current blockers and a named owner for every unresolved risk. No target attainment is claimed here.
