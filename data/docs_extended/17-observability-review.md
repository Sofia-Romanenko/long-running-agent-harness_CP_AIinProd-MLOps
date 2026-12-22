# Reliability observability review — Q3

**Synthetic test document | Monitoring and alerting | Lumen**

The operations summary reports mean time to detect of 6.1 minutes in Q3 compared with 9.5 minutes in Q2. Mean time to recover moved in the opposite direction, from 38 to 44 minutes. The observability review treats these as separate indicators and avoids claiming that improved detection has already improved end-to-end availability.

The team recommends linking each incident to monitoring evidence including the first alert, first customer-impact signal, acknowledgement and recovery confirmation. A common incident identifier would allow responders to reconstruct timelines without manually matching several dashboard screenshots or log extracts. The data should avoid retaining customer request bodies or authentication credentials.

For dispatch, useful early signals include work-order delivery delay, database lock waits and queue growth. For billing, certificate expiry, export failure rate and partner confirmation delay are more relevant. The signals should be service-specific rather than rely only on a generic infrastructure health endpoint.

The proposed dashboard also includes a clear owner for each critical alert. Operators should be able to locate the relevant escalation route and runbook directly from the alert description. The billing certificate failure demonstrates the risk of alerts that are technically generated but not operationally received.

The next-quarter review should assess whether the revised signals and ownership records reduce ambiguous escalations and improve recovery. The monitoring recommendations are not presented as newly measured improvements.
