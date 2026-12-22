# Billing integration certificate control audit

**Synthetic test document | Payments operations | Q3 close**

The September 2 billing export failure exposed weaknesses in ownership and alert routing for the payment partner service certificate. The expired certificate prevented timely generation of invoices for 3,400 customers. The recorded interruption was 48 minutes, and the postmortem states that no data was lost.

The control review distinguishes technical monitoring from the organizational response. An expiry warning is useful only if it reaches someone authorized to renew the certificate. The previous recipient mailbox had been deactivated, so the warning did not produce an actionable response. Simply adding another email notification would leave the underlying ownership problem unresolved.

Certificate monitoring has been moved to the on-call paging system. The proposed inventory should include each integration name, current expiry date, responsible team, backup owner, renewal procedure and evidence of the latest successful renewal. The inventory is scheduled for November 15, consistent with the billing postmortem.

Engineering recommends automated rotation where the partner supports it and a documented manual process for exceptions. A dry run should verify that both the current and replacement certificates are accepted during the transition. Alerts should be exercised using a test certificate approaching expiry, without disrupting live billing traffic.

This control is especially important because delayed invoice generation can increase support demand even when the underlying financial records are correct. Q4 review should distinguish the completion of monitoring improvements from the still-planned automation of certificate rotation.
