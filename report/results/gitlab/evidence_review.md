# GitLab Handbook run: evidence review

This is a post-run manual review, not a separate LLM or human-approval
experiment. The original published report and provider-call records remain
unchanged.

## Citation coverage

The agent retrieved eight distinct chunks from seven distinct source pages.
All six unique source URLs in the final report match pages retrieved in the
run. The source manifest and chunk checksums are recorded in
`real_llm.json`. Citation coverage does not guarantee that each claim is
supported with the original level of certainty.

| Finding in the report | Review against retrieved chunks |
|---|---|
| Incident Lead responsibilities and follow-up review within one business day | Supported by incident-lead, chunk 1. |
| Investigating external reports even without alerts; 99.95% availability | Supported by incident-responder, chunk 2. The figure is a goal, not measured availability. |
| Risky or potentially risky changes require a change request and a reviewed rollback plan | Supported by change-management, chunk 2; qualifying criteria and exceptions matter. |
| Mirrors and automatic deployment of alert definitions | Supported by sre-onboarding, chunk 2. |
| Redis CPU utilization decreased from above 90% to below 70% by 2023-02-10 | Supported by capacity-planning, chunk 11. The source suggests holiday effects as a possible reason for the missed forecast, not a verified cause. |
| Hosting all infrastructure in us-east1 | Overstated. Production-architecture, chunk 1, says GitLab.com's core infrastructure is *primarily* hosted there and excludes non-core servers. The absence of a failover description in an excerpt is not proof of no failover. |
| No severity definitions, on-call details or response timelines are included | Too broad if read literally: severity labels, response instructions and working-hours guidance appear in the excerpts, but complete severity definitions, on-call policy and aggregate response-time measurements are not available in the retrieved evidence. |

The correct interpretation is that the public documentation describes
procedures and selected historical case studies, not current measured
reliability of the entire company. The run demonstrates traceable retrieval,
revision and publication on real corporate documentation. It does not
establish factual perfection, independent human approval, or a controlled
retrieval-quality benchmark.
