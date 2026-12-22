# Internal operations reporting quality guide

**Synthetic test document | Management reporting | Q4 planning**

The quarterly operations report combines incident records, customer feedback, infrastructure metrics and roadmap risks. These sources use different units and reporting periods. A good report must identify how a number is defined before comparing it with another metric or incorporating it into a management summary.

The existing Q3 sources provide examples: customer-facing downtime is measured in hours and minutes, mean time to detect and mean time to recover are averages, cloud spending is recorded in US dollars, and customer feedback is represented through NPS and support ticket trends. The report should avoid treating these measures as interchangeable indicators of reliability.

An author should distinguish observed results from recommendations and planned actions. For example, the capacity report's estimate of potential reservation savings is not a realized reduction. The approved failover design is not evidence that failover has already been tested successfully. A completed incident remediation is different from a proposed next-quarter control.

When the report contains disagreement between sources, the author should flag the discrepancy for reviewer attention rather than silently choose the more favorable value. Document names and reporting periods can be retained as traceable references in the draft.

The proposed human approval step verifies factual consistency, action wording and the distinction between confirmed outcomes and future plans. It does not certify every underlying source as accurate. The guide is a small internal fixture intended to support a realistic report-generation workflow.
