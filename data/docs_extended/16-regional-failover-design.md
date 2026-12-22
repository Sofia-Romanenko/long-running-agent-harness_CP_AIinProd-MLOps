# Dispatch regional failover design review

**Synthetic test document | Platform architecture | Q4 roadmap**

The Q4 reliability roadmap includes multi-region failover for the dispatch workflow and reports that its design has been approved. Implementation and operational validation are still separate milestones. This design review describes test objectives rather than claiming that a production failover capability is already available.

A regional outage scenario should model the loss of the primary dispatch endpoint while technicians and customer requests remain active. The recovery process must preserve work-order identity and prevent a retry from creating duplicate assignments. The team should measure both the time until a secondary endpoint responds and the time until delayed work orders are delivered.

The database migration incident in July illustrates an important limitation: a replication strategy cannot necessarily protect against a problematic change applied to all regions. The migration rehearsal and lock timeout controls therefore remain relevant alongside regional redundancy. The architecture review should cover failure isolation as well as availability.

Proposed acceptance tests include endpoint unavailability, interruption during assignment confirmation, failover while a queue contains pending work and restoration of the original region. The test should compare the recovered assignment set with the original submitted work-order set.

The engineering team recommends documenting manual intervention requirements and operational ownership before an exercise. The target of keeping SEV-1 incidents under 30 minutes remains a leadership objective; measured failover behavior is needed before claiming that the design will meet it.
