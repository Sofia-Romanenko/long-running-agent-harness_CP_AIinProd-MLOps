# Incident severity classification and review guide

**Synthetic test document | Reliability governance | Q3 close**

The Q3 incident register identifies two SEV-1, five SEV-2 and seven SEV-3 production incidents. The two SEV-1 events are the July dispatch outage and the September billing export failure. The classification guide aims to make future quarterly summaries consistent across the different teams maintaining the platform.

The proposed severity decision uses verified customer impact, scope of affected workflows and availability of acceptable workarounds. An alert count alone is not a suitable severity measure. Multiple alerts can describe one interruption, whereas a single failed integration may have a wide customer impact.

For each incident, the responsible team should record an identifier, affected services, severity, initial detection time, recovery time, customer-facing downtime and remediation owner. Updates should preserve the original event record and the reason for any classification change. This allows quarterly reporting to avoid counting the same incident multiple times.

The guide recommends distinguishing incident closure from completion of follow-up actions. A service may be restored while a preventive engineering change remains open. The quarterly review should record both the customer impact of the incident and the current status of the corrective action.

The Q4 targets for SEV-1 duration and mean time to recover remain those in the approved reliability roadmap. The guide is a proposed reporting control and does not change the existing Q3 incident counts or historical downtime figures.
