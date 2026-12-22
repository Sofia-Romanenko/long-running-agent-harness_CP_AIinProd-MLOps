# Postmortem: September 2 billing export failure
Root cause: an expired service certificate for the payment partner integration; the renewal alert went to a deactivated mailbox.
Impact: invoices for 3,400 customers were generated 48 minutes late; no data was lost.
Action items: move certificate monitoring to the on-call paging system (done), inventory all certificates with owners (due Nov 15).
