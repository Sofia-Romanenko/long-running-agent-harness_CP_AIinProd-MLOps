# Maintenance window coordination policy proposal

**Synthetic test document | Release management | Q4 planning**

Enterprise customers requested advance notice of planned maintenance in the Q3 feedback digest. The dispatch migration incident occurred during a peak operating period, highlighting the need to coordinate intrusive changes with operational demand. This policy proposal describes planning controls, not an assertion that all changes now occur during maintenance windows.

A proposed change record includes the service, reason for maintenance, affected customer workflows, expected duration and recovery route. For database migrations, the record must also include the rehearsal result and planned lock timeout. The release manager should confirm the operations team can monitor the change and contact the appropriate engineering owner.

The customer notification should explain potential disruption in ordinary language and identify the channel for status updates. A change that does not affect a customer workflow should not be presented as an outage merely because it involves infrastructure maintenance. Conversely, potential customer impact should not be omitted to make the communication more reassuring.

The procedure recommends a pre-release check of known business activity and anticipated peak demand. If the potential impact is greater than expected, the release owner may propose rescheduling or revise the deployment plan with the relevant approver.

After the maintenance window, the team should confirm critical workflow health and document deviations from the plan. The Q4 status-page work may eventually support this communication, but existing channels remain necessary until that functionality is delivered.
