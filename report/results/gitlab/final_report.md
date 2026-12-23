# GitLab Production Infrastructure Reliability: Handbook Assessment (snapshot e696ce2e)

## Summary
GitLab documents detailed procedures for incident response, change management, monitoring and capacity planning. Almost all of the evidence is **documented policy**. The only **measured outcomes** are a few capacity-planning case studies. The excerpts contain no uptime, MTTR, incident count or change failure rate data.

## Documented Procedures (policy, not measured performance)
- **Incident Lead:** Posts regular `/incident update` summaries, restricts issues according to data classification, keeps an accurate customer-impact timeline, states the root cause plainly, and reviews follow-ups within one business day. [Source](https://gitlab.com/gitlab-com/content-sites/handbook/-/blob/e696ce2ed8feeff912d452ca279377acb6172437/content/handbook/engineering/infrastructure-platforms/incident-management/roles/incident-lead.md)
- **EOC:** Investigates external reports that have no alerts as S3/S4 incidents ("No alerts is not the same as no problem") and fixes noisy alerts. The 99.95% availability figure is a **target**. [Source](https://gitlab.com/gitlab-com/content-sites/handbook/-/blob/e696ce2ed8feeff912d452ca279377acb6172437/content/handbook/engineering/infrastructure-platforms/incident-management/roles/incident-responder.md)
- **Change management:** Changes that are risky, or "maybe" risky, require a change request with a reviewed rollback plan. Defined exemptions cover low-risk and auto-deployed MRs. [Source](https://gitlab.com/gitlab-com/content-sites/handbook/-/blob/e696ce2ed8feeff912d452ca279377acb6172437/content/handbook/engineering/infrastructure-platforms/change-management/_index.md)
- **Tooling resilience:** Critical repos use ops.gitlab.net, with mirrors in case GitLab.com is down. Alerts are applied automatically from the runbooks repo. [Source](https://gitlab.com/gitlab-com/content-sites/handbook/-/blob/e696ce2ed8feeff912d452ca279377acb6172437/content/handbook/engineering/infrastructure-platforms/production-engineering/networking-and-incident-management/sre-onboarding.md)

## Measured / Historical Incidents
- **Redis-cache CPU saturation (capacity-planning#364):** Holiday data skewed the Tamland forecast, so it missed the saturation. Incident production#8335 surfaced the problem first. The `gprd` rollout, which had been delayed by staff availability, was pulled forward. CPU fell from above 90% to below 70% by 2023-02-10. [Source](https://gitlab.com/gitlab-com/content-sites/handbook/-/blob/e696ce2ed8feeff912d452ca279377acb6172437/content/handbook/engineering/infrastructure-platforms/capacity-planning.md)
- **go_memory (capacity-planning#42):** Tamland predicted saturation within 30 days. The issue was escalated and fixed by the owning team (same source).

## Risks and Evidence Limitations
- **Inference:** All documented infrastructure is in GCP `us-east1`, and the excerpts describe no multi-region failover. [Source](https://gitlab.com/gitlab-com/content-sites/handbook/-/blob/e696ce2ed8feeff912d452ca279377acb6172437/content/handbook/engineering/infrastructure-platforms/production/architecture/_index.md)
- Seasonal anomalies can mislead forecasts, and remediation timing depended on staffing.
- The evidence shows that procedures exist, not that they are followed or effective.
- No severity definitions, on-call details or response timelines are included. The outcome of capacity-planning#45 is truncated.

## Recommended Actions
1. Obtain measured availability, MTTR and change-failure data to compare against the 99.95% target.
2. Review how Tamland handles holiday and seasonal effects.
3. Confirm whether regional failover exists for the datastores and Kubernetes clusters.
4. Retrieve the outcome of capacity-planning#45 and the full severity and on-call documentation.
