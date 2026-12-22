# Dispatch outage customer impact assessment

**Synthetic test document | Service delivery | Q3 retrospective**

The July 18 dispatch outage prevented technicians from receiving new work orders while a jobs-table migration blocked database access. The existing incident postmortem identifies 1,920 delayed orders and 212 missed service windows. The customer impact analysis uses those counts without adding estimates for orders that were not observed.

A delayed order and a missed service window are different operational indicators. A technician may still complete an order within the promised service window after dispatch resumes. The missed-window figure is therefore treated as the more direct service-level impact, while the delayed-order count reflects the broader interruption to scheduling.

The proposed follow-up samples affected work orders to establish whether late arrivals were caused by dispatch downtime, travel distance, technician availability or other factors. Support feedback alone cannot establish the cause of every delayed appointment. Customer communication should acknowledge the outage without attributing unrelated scheduling problems to it.

For Q4, the service delivery team recommends adding an incident identifier to delayed-order reporting. This would allow support tickets, dispatch monitoring and missed-window records to be joined more reliably in retrospective analysis. The correlation is intended to clarify impact, not to collect personal information.

A weekly review should monitor the backlog following each operational incident and document when normal dispatch performance is restored. The proposed measurements help distinguish system recovery from customer recovery, since appointments may continue to run late after the application becomes available.
