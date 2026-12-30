# Mobile Network Operations — Soldier-Operated, On-The-Move, PACE & Attrition-Survivable 5G RAN

This documentation hub covers the complete cross-repository **Mobile Network Operations** suite implemented across **OCUDU** (`src/ocudu`, branch `feat/mobile-ops-ready` atop `feat/defense-ready`) and **5G-Testbed** (`feat/mobile-ops` atop `feat/defense-docs`).

All documentation, formal test case specifications, requirements traceability matrices, verification scripts, and executive/technical slide decks reside here in the `5g-testbed` repository (`docs/mobile-ops/`).

---

## 1. Executive Presentation & Verification References

| Deliverable | Description |
| :--- | :--- |
| [OCUDU_Mobile_Network_Operations_Overview.pptx](OCUDU_Mobile_Network_Operations_Overview.pptx) | 12-slide widescreen technical & executive presentation with 300-DPI architecture, PACE, attrition failover, CRDT/DTN, and verification diagrams |
| [OCUDU_Mobile_Network_Operations_Overview.pdf](OCUDU_Mobile_Network_Operations_Overview.pdf) | Native PowerPoint-exported PDF briefing deck |
| [OCUDU_Mobile_Defense_OV1.png](OCUDU_Mobile_Defense_OV1.png) / [PDF](OCUDU_Mobile_Defense_OV1.pdf) | DoDAF OV-1 High-Level Operational Concept Graphic showing how all 38 Defense (`DEF-*`) and Mobile Ops (`MOB-*`) capabilities enable the tactical mission |
| [TEST_CASES_AND_VERIFICATION.md](TEST_CASES_AND_VERIFICATION.md) | Formal test case specification (TC-IDs, preconditions, exact commands, expected outputs) for all 15 `MOB-*` requirements |
| [REQUIREMENTS_TRACEABILITY.md](REQUIREMENTS_TRACEABILITY.md) | Cross-repo Requirements Traceability Matrix mapping all 15 `MOB-*` requirements -> branches -> source files -> 93 automated test cases |
| [YAML_FEATURE_TOGGLES.md](YAML_FEATURE_TOGGLES.md) | Complete YAML config enable/disable reference covering all 38 Defense (`DEF-*`) & Mobile Ops (`MOB-*`) features across OCUDU and 5G-Testbed |

---

## 2. Architecture & Cross-Repository Branch Map

| Workstream | Repository & Feature Branch | Requirements | Capabilities Implemented | Detailed Guide |
| :--- | :--- | :--- | :--- | :--- |
| **WS1: Autonomous RF, Sync Hop & Dynamic IAB** | `OCUDU` (`feat/mobile-autonomous-rf-hop`) | `MOB-RF-001` .. `003` | Tactical SON (PCI mod-3/6/30, PRACH, co-channel deconfliction), SFN-aligned synchronized bubble hopping (`sync_hop_schedule`/`status`), weighted IAB parent scoring + loop-free make-before-break re-parenting, Doppler pre-compensation, ARP-ordered group handover batching | [01_autonomous_rf_sync_hop_iab.md](01_autonomous_rf_sync_hop_iab.md) |
| **WS2: Stun/Kill Revocation, EW OODA & PC5 Sidelink** | `OCUDU` (`feat/mobile-attrition-revocation-ooda`) | `MOB-ATT-001` .. `003` | MbedTLS HMAC-SHA256 signed compromised-node revocation (`revoke_node`/`revocation_list`) wired into `ue_security_manager`, zero-latency closed-loop EW OODA engine (`ooda_policy_set`/`status`), TS 38.331 PC5 Sidelink Mode-2 EMCON fallback & U2N relay controller (`sidelink_pool_set`/`status`) | [02_attrition_revocation_ooda_sidelink.md](02_attrition_revocation_ooda_sidelink.md) |
| **WS3: PACE Orchestrator, Traffic Shedding & MCPTT/RoIP** | `5g-testbed` (`feat/mobile-pace-orchestrator`) | `MOB-PACE-001` .. `003` | Multi-transport P/A/C/E engine with hysteresis, live prober & HTTP API, priority DSCP/Linux `tc`/`iptables` traffic shedding, 3GPP MCPTT floor server w/ emergency preemption, localhost UDP RoIP radio bridge, lossless >74% CoT compressor | [03_pace_orchestrator_mcptt_roip.md](03_pace_orchestrator_mcptt_roip.md) |
| **WS4: Attrition Mesh, CRDT Sync & Split-Brain DTN** | `5g-testbed` (`feat/mobile-attrition-mesh`) | `MOB-MESH-001` .. `003` | Leaderless weighted Donor/CU-CP election (<3s failover, cascading 3->2->1 attrition, split-brain reconciliation), LWW-Element-Set + Vector-Clock CRDT offline subscriber & revocation-wins gossip + Aether `simapp.yaml` export, RFC 9171 DTN store-and-forward bundle router | [04_attrition_mesh_crdt_dtn.md](04_attrition_mesh_crdt_dtn.md) |
| **WS5: Encrypted MDL, Soldier C2 Console & A/B Recovery** | `5g-testbed` (`feat/mobile-soldier-mdl-c2`) | `MOB-OPS-001` .. `003` | AES-256-GCM + HKDF + HMAC-SHA256 `.mdl` Mission Data Load & zero-touch OCUDU YAML provisioner, dark NVG Push-Button Battle-Drill C2 Web UI (5 atomic drills + `DEF-OAM-001` HMAC + TAK CoT 2.0 overlay targeting existing `tak-server:8087`), immutable A/B watchdog rollback manager | [05_soldier_mdl_c2_console_ab_recovery.md](05_soldier_mdl_c2_console_ab_recovery.md) |
| **Integrated Branches** | `OCUDU` (`feat/mobile-ops-ready`) & `5g-testbed` (`feat/mobile-ops`) | **All 15 `MOB-*`** | Unified deployable mobile-operations baseline atop `feat/defense-ready` & `feat/defense-docs` | This Hub |

### Synergy With Existing Workspace Branches (Zero Duplication)
- **TAK Server & NTPF Topology Plugin (`feat/takx-ntpf-plugin`, `feat/ntpf-5gc`):** `services/soldier_c2_console/atak_comms_overlay.py` and `services/pace_orchestrator` emit standard TAK CoT 2.0 XML directly toward the existing `tak-server:8087`.
- **Beam Nulling & PRB Blanking dApps (`feat/dapp-beam-nulling`, `feat/dapp-prb-blanking`):** Complement `MOB-ATT-002` OODA & `MOB-RF-002` synchronized hopping.
- **Kamailio VoNR & IMS (`feat/aether-ims-kamailio`) & Defense Baseline (`feat/defense-ready`):** Provide the encrypted VoNR/IMS data plane and 23 `DEF-*` foundation underneath Mobile Network Operations.

---

## 3. Quick-Start Verification

```bash
# 1. Fast verification: cross-repo RTM audit + 36 OCUDU C++ GoogleTests + 57 5G-testbed pytest cases
make verify-mobile-ops-fast

# 2. Full verification: fast suite + live 5G SA E2E attach, ICMP ping, PCAP audit, and live log redaction check
make verify-mobile-ops
```
