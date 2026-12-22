# Q3 availability and error-budget review — Lumen

**Synthetic test document | Site reliability engineering | Q3 close**

The quarterly incident summary reports 3 hours 41 minutes of customer-facing downtime against a service-level objective budget of 4 hours 22 minutes. The availability objective is 99.8 percent. The stated figures imply 41 minutes of remaining downtime budget, assuming both totals use the same measurement scope and reporting period.

The largest interruptions were the July dispatch outage and the September billing export failure. These were different service failures with different remediation owners. The reliability review recommends keeping the aggregate availability measure while also tracking service-specific impact, because an acceptable quarterly average can hide a serious disruption in one workflow.

Detection time improved from 9.5 minutes in Q2 to 6.1 minutes in Q3, while mean time to recover increased from 38 to 44 minutes. This combination suggests that earlier detection alone was insufficient to shorten recovery. The team should review rollback readiness, dependency ownership and escalation handoffs before selecting further monitoring investments.

The proposed dashboard separates customer-facing downtime, internal alert duration and incident severity. Internal alerts without customer impact should not automatically consume customer-facing downtime budget. Likewise, a single incident spanning several monitoring systems should be counted once in the service-level register.

For Q4, the existing targets are a maximum SEV-1 duration of 30 minutes and average recovery below 35 minutes. The review recommends monitoring both throughout the quarter and recording any deviations with an assigned follow-up owner.
