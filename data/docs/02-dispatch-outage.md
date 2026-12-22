# Postmortem: July 18 dispatch outage
Root cause: a schema migration on the jobs table held an exclusive lock for 64 minutes during peak dispatch hours.
Technicians could not receive new work orders; 1,920 orders were delayed, 212 missed their service window.
Contributing factors: migration was not tested against production-sized data; no lock timeout was configured.
Action items: enforce lock_timeout on all migrations (done), add a pre-deploy migration rehearsal on a snapshot (in progress, due Oct 30).
