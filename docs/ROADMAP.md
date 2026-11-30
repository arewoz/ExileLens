# ExileLens roadmap

This is the current roadmap for build synchronization. Historical release scope and other workstreams remain in [1.0-HARDENING-PLAN.md](1.0-HARDENING-PLAN.md).

| Milestone | Scope | Status |
| --- | --- | --- |
| R3.0 — Local PoB Build Sync & Supporter Automation | Free manual sync of the selected local PoB2 file; opt-in Automatic PoB Sync behind the existing signed Supporter capability gate | Implemented; production Supporter policy activation remains a separate step. No release or cloud-policy activation in this change |
| R3.1+ — Official GGG Account Integration / Character Sync | Officially authorized account and live-character provider | **BLOCKED_EXTERNAL** until legitimate application access is available |

R3.0 observes local saves, including equipment, gems, passive tree, configuration and loadouts. It does not observe changes made directly in PoE2. R3.1+ must use the existing source identity/revision and transactional PoB loading boundary. No speculative OAuth, PoB credential reuse, UI automation, impersonation or undocumented character endpoints are implemented.

See [R3.0 implementation and validation](R3-0-POB-BUILD-SYNC.md) for the local synchronization contract and entitlement activation requirement.
