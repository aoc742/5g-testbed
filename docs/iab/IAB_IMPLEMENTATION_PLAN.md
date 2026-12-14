# Commercial-Grade 3GPP Rel-16 / Rel-17 / Rel-18 IAB & Mobile IAB (mIAB) Master Implementation Plan
**Target Stack:** OCUDU (`ocucp` / `ocuup` / `odu`) + Duranta 5G NR UE (`nr-uesoftmodem` as IAB-MT) + Open5GS / Commercial 5GC  
**Target 3GPP Baseline:** Release 16 IAB Core + Release 17 Enhancements + **Release 18 Mobile IAB (`mIAB`) & Inter-Donor Migration** + **NR-DC Simultaneous Dual-Parent Backhaul**  
**Validation Progression:** Unit & Fuzz Tests → Deterministic No-RF Multi-Node Integration → Multi-Node ZMQ Virtual RF Broker → Real-Time In-Band Half-Duplex TDD Over-The-Air (OTA)

---

## 1. Locked Architectural Decisions (Finalized via Design Review)

| Decision Area | Locked Choice | Rationale & Codebase Impact |
| :--- | :--- | :--- |
| **3GPP Release Scope** | **Full Rel-16 + Rel-17 + Rel-18 `mIAB`** (incl. inter-donor migration across F1-terminating & non-F1-terminating Donor-CUs over XnAP) | OCUDU already ships Rel-18.8.0 ASN.1 (`miabf1_setup_trigger_s`, `mobile_iab_support_r18_present`, `mobile_iab_authorized_e`) and has a live `lib/xnap/` framework. |
| **Duranta RRC ASN.1** | **Full Rel-18.8.0 RRC ASN.1 grammar** (`nr-rrc-18.8.0.asn1`) | Eliminates extension-bit drift against OCUDU `v18.8.0`; executed in **Phase 0** so all RRC work builds on exact Rel-18.8.0 C structs from Day 1. |
| **5GC Authorization** | **Strict 3GPP NGAP** (`IAB-Authorized` / `Mobile-IAB-Authorized`) in OCUDU CU-CP + opt-in `default: false` lab flag for unmodified Open5GS | Commercial-compliant out of the box (verified via strict mock AMF unit/integration tests) while immediately runnable against stock Open5GS in lab mode. |
| **Colocated Node BAP** | **Split fast-path BAP** (`MT-BAP` in Duranta + `DU-BAP` in OCUDU) bridged by zero-copy **POSIX SHM ring** + **Unix control socket** in a shared Linux netns (`oaibap0`) | Achieves `< 100 µs` transit forwarding without an extra daemon hop and matches real commercial Linux IAB node deployment. |
| **Parent Connectivity** | **Single-active-parent multi-hop + Rel-18 inter-donor migration** (Phases 4–7) **AND NR-DC simultaneous dual-parent BH** (Phase 8) | Delivers end-to-end commercial multi-hop & mobile IAB first without blocking on dual-CG NR-DC refactoring, then layers MCG+SCG dual-parent redundancy cleanly. |
| **ZMQ RF Simulation** | **Dedicated C++ Multi-Node ZMQ Virtual RF Broker** (`tools/zmq-rf-broker/`) with live attenuation/mobility API | Avoids invasive rewrites of OCUDU/Duranta 1-to-1 ZMQ drivers while enabling dynamic discovery, multi-hop isolation, mobile IAB roaming, and NR-DC dual-parent tests. |
| **OTA Spectrum Mode** | **In-Band Half-Duplex TDD** (shared Band n78 carrier: H/S/NA, DCI format 2_5, Guard Symbols, `T_delta` Case 1/6/7 timing alignment) | Commercial spectral efficiency on a single carrier; TDM partitioning also cleanly supports single-RF half-duplex operation. |
| **Backhaul Security** | **Full TS 33.501 NDS/IP IPsec** (`xfrm`/strongSwan IKEv2 + E1AP `IAB PSK Notification`), toggleable off for early ZMQ debug and enforced for commercial/OTA | Protects F1-C (SCTP) and F1-U (GTP-U) over the wireless BAP backhaul per 3GPP commercial mandates while preserving readable PCAPs during early L2/L3 bring-up. |
| **Traceability & Verification** | **Automated enforcement at every phase gate** (`requirements.yaml` → source code → GTest + `tshark` PCAP verification scripts) | Guarantees every 3GPP requirement is human-auditable and machine-verified on every milestone. |

---

## 2. Codebase Audit Baseline

| Repository | Base Branch / HEAD | Current ASN.1 | Existing IAB / SCG / XnAP Readiness |
| :--- | :--- | :--- | :--- |
| **Workspace Root** (`.`) | `main` | N/A | 5-container Docker Compose stack; `BUILD_TESTS=OFF` in OCUDU build script (to be enabled in Phase 0). |
| **OCUDU** (`src/ocudu`) | `main` (`4c95ed45`) | **Rel-18**: RRC/F1AP/NGAP `v18.8.0`, E1AP `v18.5.0`, XnAP `v18.7.0` | **All Rel-16/17/18 IAB/mIAB/BAP ASN.1 codecs exist.** `lib/xnap/` has SCTP gateway + Xn Setup + Retrieve UE Context. **0 lines** of runtime IAB/BAP or SCG/NR-DC code. `MAX_LCID = 32` in `lcid.h`. |
| **Duranta UE** (`src/openairinterface5g`) | `develop` (`0ca78095`) | **Rel-17**: NR RRC `v17.3.0` (`nr-rrc-17.3.0.asn1`) | **130+ Rel-16/17 IAB ASN.1 IEs exist**; needs `nr-rrc-18.8.0.asn1` for Rel-18 `mIAB`. **0 lines** of runtime IAB/BAP code. `rrc_UE.c` stops at `v1530` & asserts `!IS_SA_MODE` on `secondaryCellGroup` (`rrc_UE.c:1284, 1842`). RLC/MAC hardcode `NR_MAX_NUM_LCID = 32`. |

---

## 3. Target 3GPP System Architecture (Multi-Hop + Rel-18 Inter-Donor mIAB + NR-DC)

### 3.1 Network Topology & Multi-Donor Inter-Operation

```mermaid
flowchart LR
    subgraph CORE["5G Core (Open5GS / Commercial 5GC)"]
        AMF["AMF / UDM (N2 NGAP)"]
        UPF["UPF (N3 GTP-U)"]
    end

    subgraph DONOR1["IAB-Donor 1 (F1-Terminating Donor-CU)"]
        CUCP1["Donor-CU-CP 1 (ocucp)\nTopology Engine + Dynamic BAP Routing"]
        CUUP1["Donor-CU-UP 1 (ocuup)\nF1-U + DSCP/FlowLabel + IPsec"]
        DDU1["Donor-DU 1 (odu)\nIP-to-BAP + BH-RLC"]
    end

    subgraph DONOR2["IAB-Donor 2 (Non-F1-Terminating / Target Donor)"]
        CUCP2["Donor-CU-CP 2 (ocucp)\nRel-18 mIAB Target / SN-CU"]
        DDU2["Donor-DU 2 (odu)\nIP-to-BAP + BH-RLC"]
    end

    subgraph IAB1["Stationary IAB-Node 1 (Hop 1)"]
        MT1["Duranta IAB-MT (MT-BAP)"]
        BUS1["SHM Ring + Control UDS"]
        DU1["OCUDU IAB-DU (DU-BAP)"]
    end

    subgraph MIAB["Rel-18 Mobile IAB-Node / Hop-2 IAB-Node"]
        MT2["Duranta IAB-MT (Rel-18 mIAB / NR-DC MCG+SCG)"]
        BUS2["SHM Ring + Control UDS"]
        DU2["OCUDU IAB-DU (F1 anchored at Donor-CU 1)"]
    end

    UE["Access UE (Duranta UE)"]

    AMF ---|"N2 (NGAP)"| CUCP1
    AMF ---|"N2 (NGAP)"| CUCP2
    UPF ---|"N3 (GTP-U)"| CUUP1
    CUCP1 ---|"Xn-C (XnAP: mIAB Migration & NR-DC)"| CUCP2
    CUCP1 ---|"E1AP"| CUUP1
    CUCP1 ---|"F1-C (IPsec)"| DDU1
    CUUP1 ---|"F1-U (IPsec)"| DDU1
    CUCP2 ---|"F1-C"| DDU2
    DDU2 -.->|"Routed IP Backhaul (Anchored F1 to Donor-CU 1)"| CUCP1
    DDU2 -.->|"Routed IP Backhaul (Anchored F1-U to Donor-CU-UP 1)"| CUUP1

    DDU1 ---|"NR BH (BH-RLC + BAP)"| MT1
    MT1 --- BUS1
    BUS1 --- DU1
    DU1 ---|"NR BH (Primary / MCG)"| MT2
    DDU2 -.->|"NR BH (mIAB Target / NR-DC SCG)"| MT2
    MT2 --- BUS2
    BUS2 --- DU2
    DU2 ---|"NR Access Uu"| UE
```

### 3.2 Colocated IAB-Node Internal Architecture (Duranta IAB-MT ↔ OCUDU IAB-DU)

```mermaid
flowchart TB
    subgraph IAB_NODE["Colocated IAB-Node (Shared Linux NetNS + /dev/shm)"]
        subgraph IP_PLANE["Local IP / TS 33.501 IPsec Plane (oaibap0 TUN + xfrm)"]
            F1C["OCUDU IAB-DU F1-C (SCTP over IPsec)"]
            F1U["OCUDU IAB-DU F1-U (GTP-U over IPsec)"]
            OAM["OAM / Management IP"]
        end

        subgraph MT_PROC["Duranta Process (nr-uesoftmodem --iab-mt)"]
            MT_RRC["NR RRC UE (Rel-18.8.0 ASN.1: IAB/mIAB/NR-DC)"]
            MT_BAP["MT-BAP Entity (UL/DL Routing, Local Reroute, Ctrl PDUs)"]
            MT_RLC["NR RLC AM (16-bit BH-RLC Channels: MCG + SCG)"]
            MT_MAC["NR MAC UE (2-oct eLCID, Pre-BSR, T_delta, GuardSym)"]
            MT_PHY["NR PHY UE (OTA Sync, H/S/NA, DCI 2_5, Case 1/6/7)"]
        end

        subgraph IPC["Real-Time Local Bus (Sub-100us)"]
            DATA_RING["Lock-Free POSIX SHM BAP Transit Ring (MT-BAP <-> DU-BAP)"]
            CTRL_BUS["Unix Domain Control Socket (IP/BAP Config, Timing, H/S/NA, Pre-BSR, BH-RLF)"]
        end

        subgraph DU_PROC["OCUDU Process (odu --iab-du)"]
            DU_MGR["DU Manager (F1AP, BH-RLC, H/S/NA, mIAB PCI/RACH)"]
            DU_BAP["DU-BAP Entity (Child-Hop Routing + Rel-17 Header Rewrite)"]
            DU_RLC["OCUDU RLC AM (BH-RLC Channels + Access DRB/SRB)"]
            DU_MAC["OCUDU MAC + Scheduler (2-oct eLCID, H/S/NA, DCI 2_5)"]
            DU_PHY["OCUDU PHY / RU (Disciplined SFN0 + Half-Duplex Mute)"]
        end

        F1C --- MT_BAP
        F1U --- MT_BAP
        OAM --- MT_BAP
        MT_RRC --> MT_BAP
        MT_BAP --- MT_RLC
        MT_RLC --- MT_MAC
        MT_MAC --- MT_PHY

        MT_BAP <---> DATA_RING
        DATA_RING <---> DU_BAP
        MT_PHY <---> CTRL_BUS
        MT_MAC <---> CTRL_BUS
        CTRL_BUS <---> DU_MAC
        CTRL_BUS <---> DU_PHY

        DU_MGR --> DU_BAP
        DU_BAP --- DU_RLC
        DU_RLC --- DU_MAC
        DU_MAC --- DU_PHY
    end
```

---

## 4. Dynamic BAP Routing, Rel-18 Inter-Donor Migration & NR-DC Routing Design

**Zero static topology bindings:** An IAB-MT or mobile IAB-MT discovers and attaches dynamically to any cell broadcasting `iab-Support-r16 = true` (or `mobileIAB-Support-r18 = true` for `mIAB`).

1. **CU-CP Live Topology Graph (`lib/cu_cp/iab/`):**
   - Tracks all Donor-DUs, stationary IAB-nodes, and mobile IAB-nodes (`bap_address`, `gnb_du_id`, `cu_ue_index`, F1-terminating vs non-F1-terminating role, TNL IP allocations, MCG/SCG parent edges, hop count, RSRP/BLER/congestion weights).
   - **Dynamic Route Computation (`iab_route_calculator`):** Runs Dijkstra / Yen's K-shortest paths to compute loop-free primary and disjoint backup `{Destination BAP Address (10-bit), Path ID (10-bit)}` entries and BH-RLC channel mappings across all affected hops.
   - **Atomic F1AP/RRC Rollout:** Pushes `IAB TNL Address Allocation`, `UE Context Modification` (BH-RLC channels), `BAP Mapping Configuration` (including Rel-17 BAP Header Rewriting entries) to every affected Donor-DU and intermediate IAB-DU, and `RRCReconfiguration` (`bap-Config-r16`, `iab-IP-AddressConfigurationList-r16`) to the IAB-MT.
2. **Local Fast Rerouting (TS 38.340 §5.2.1.2):**
   - On ingress/egress BH RLF or congestion, BAP immediately switches to an alternate Routing Entry matching the same `Destination BAP Address` with a different `Path ID` (and rewrites the BAP header if configured for Rel-17 multi-path / inter-donor routing).
3. **Rel-18 Inter-Donor Mobile IAB (`mIAB`) Migration (TS 38.401 §8.16 & TS 38.423):**
   - **F1-Terminating Donor-CU (Donor-CU 1)** keeps the mobile IAB-DU's F1-C/F1-U terminated continuously (so Access UEs served by the moving `mIAB` experience zero F1 teardown!).
   - When the mobile IAB-MT roams into **Donor-CU 2 (Non-F1-Terminating)**, Donor-CU 1 and Donor-CU 2 coordinate over **XnAP** (`Handover Request` with `mIAB` context, `IAB Transport Migration Management` / `Modification`, `IAB Resource Coordination`):
     - Donor-CU 2 allocates a new TNL IP from Donor-DU 2 (`IAB TNL Address Allocation`) and programs Donor-DU 2's BAP routing table to forward the mobile IAB-node's F1-C/F1-U packets to Donor-CU 1 over the IP transport network.
     - Mobile IAB-DU updates its F1-C SCTP / F1-U GTP-U transport endpoints (`mIAB-F1-Setup-Trigger` / `Outcome-Notification` & E1AP `IAB UP TNL Address Update`) smoothly without dropping attached Access UEs.
4. **NR-DC Simultaneous Dual-Parent Backhaul (Phase 8, TS 38.401 §6.11.4 / §8.15):**
   - IAB-MT maintains simultaneous **MCG (Master Parent DU)** and **SCG (Secondary Parent DU)** BH-RLC links with independent or shared BAP addresses.
   - BAP routes traffic dynamically across MCG and SCG BH-RLC channels based on QoS/DSCP/Flow Label and performs sub-frame local rerouting to the surviving cell group upon single-link BH RLF.

---

## 5. Comprehensive 3GPP Specification Traceability Matrix

Every requirement is registered in **`docs/iab/requirements.yaml`** (`REQ-IAB-*`) and rendered to **`docs/iab/spec_traceability_matrix.md`**, enforced by `scripts/verify_traceability.py` and `scripts/verify_iab_pcap.py` at every phase gate.

| 3GPP Spec | Scope / Title | Key Clauses Covered (Rel-16 / Rel-17 / Rel-18) | Owning Components | Automated Verification |
| :--- | :--- | :--- | :--- | :--- |
| **TS 38.300** | NR & NG-RAN Overall | §4.7 (IAB & Rel-18 Mobile IAB Architecture, Multi-Hop, NR-DC, Inter-Donor, Timing) | All | Architecture Audit + E2E |
| **TS 38.401** | NG-RAN Architecture | §6.11 (IAB/mIAB), §8.12 (Integration), §8.13 (Migration), §8.14 (BH RLF), §8.15 (Topology Adaptation / NR-DC), §8.16 (Inter-Donor & Rel-18 mIAB Migration), §8.17 (Resource Multiplexing) | `ocucp`, `ocuup`, `odu`, `duranta-ue` | No-RF Sim + ZMQ + PCAP |
| **TS 38.340** | **BAP Specification** | §4 (Arch), §5.1–§5.2 (TX/RX Routing, BH-RLC Mapping, Rel-17 Header Rewriting, Local Rerouting), §5.3 (Flow Control), §5.4 (BH RLF Ind & Recovery), §6.1–§6.2 (Data/Ctrl PDU Formats) | `ocudu/lib/bap`, `duranta/nr_bap` | GTest + Fuzz + Golden Vectors |
| **TS 38.331** | **NR RRC (v18.8.0)** | §5.2.2.4.2 (`iab-Support-r16`, `mobileIAB-Support-r18`), §5.3.3.4 (`iab-NodeIndication-r16`, `mobileIAB-NodeIndication-r18`), §5.3.5 (`BAP-Config-r16`, `BH-RLC-ChannelConfig-r16`, `IAB-IP-AddressConfigurationList-r16`, `IAB-ResourceConfig-r17`, `mrdc-SecondaryCellGroupConfig`), §5.3.10 (BH RLF), §5.7.11 (`IABOtherInformation-r16`), §6.2–§6.3 (Rel-18.8.0 IEs & Capabilities) | `ocudu/lib/rrc`, `ocudu/lib/du`, `duranta/RRC/NR_UE` | GTest + ASN.1 Roundtrip + `tshark` |
| **TS 38.304** | UE Idle / Inactive | §5.2.3.2 (`iab-Support-r16`, `mobileIAB-Support-r18`, `iab-Barred`, `mobileIAB-Barred` cell selection) | `duranta/RRC/NR_UE` | GTest + Multi-Cell ZMQ |
| **TS 38.322** | NR RLC | §4.2, §5.2–§5.3 (RLC AM over 16-bit BH-RLC channels, max-retx → BH RLF, buffer occupancy) | `ocudu/lib/rlc`, `duranta/nr_rlc` | GTest + Stress Integration |
| **TS 38.321** | NR MAC | §5.4.5a (Pre-emptive BSR), §5.27 (Guard Symbols & `T_delta`), §6.1.2–§6.2.1 (1-oct & 2-oct eLCID `33`/`34`), §6.1.3.25 (`T_delta`), §6.1.3.26 (Pre-emptive BSR), §6.1.3.28–29 (Desired/Provided Guard Symbols), Rel-17 Extended LCGs | `ocudu/lib/mac`, `ocudu/lib/scheduler`, `duranta/NR_MAC_UE` | GTest + PDU Fuzz + ZMQ |
| **TS 38.470 / 472** | F1 General & Data | F1-C (SCTP/IP) & F1-U (GTP-U/UDP/IP) over wireless BAP, DSCP & IPv6 Flow Label | `ocudu/lib/f1ap`, `lib/f1u`, `duranta/nr_bap` | Integration + ZMQ |
| **TS 38.473** | **F1AP (v18.8.0)** | §8.2 (`F1 Setup`, `DU/CU Config Update` H/S/NA, STC, mIAB PCI/RACH), §8.3 (`UE Context` BH-RLC & `BH-Info`), §8.14 (`BAP Mapping Config`), §8.15 (`IAB TNL Address Allocation`), §8.16 (`IAB UP Config Update`), §8.17 (`IAB Congestion`), Rel-18 **`mIAB F1 Setup Trigger` / `Outcome Notification`** | `ocudu/lib/f1ap`, `lib/cu_cp`, `lib/du` | GTest + Multi-DU Sim + `tshark` |
| **TS 38.463** | **E1AP (v18.5.0)** | §8.2.9 (`IAB UP TNL Address Update`), §8.2.10 (`IAB PSK Notification`), §9.3 (DSCP / IPv6 Flow Label) | `ocudu/lib/e1ap`, `lib/cu_cp`, `lib/cu_up` | GTest + Integration + `tshark` |
| **TS 38.413** | **NGAP (v18.8.0)** | `IAB-Supported`, `Mobile-IAB-Supported`, `IAB-Node-Indication`, `Mobile-IAB-Node-Indication`, `IAB-Authorized`, `Mobile-IAB-Authorized`, Causes `(Mobile-)IAB not authorized` | `ocudu/lib/ngap`, `lib/cu_cp` | GTest + Strict Mock AMF + `tshark` |
| **TS 38.423** | **XnAP (v18.7.0)** | Inter-Donor `IAB Transport Migration Management` / `Modification`, `IAB Resource Coordination`, `S-Node Addition/Modification/Release` (NR-DC dual-parent), `mIAB` HO transfer | `ocudu/lib/xnap`, `lib/cu_cp` | GTest + Dual-CU Sim + ZMQ |
| **TS 38.211–214** | NR PHY (IAB PHY) | TS 38.213 §4.2 (OTA Timing Cases 1/6/7, `T_delta`), §14 (H/S/NA symbols, **DCI format 2_5** / AI-RNTI, Guard Symbols), TS 38.211 (PRACH scaling `prach-ConfigurationPeriodScaling-IAB-r16`) | `ocudu/lib/scheduler`, `lib/phy`, `lib/ru`, `duranta/openair1` | GTest + PHY Sim + OTA |
| **TS 38.174 / 176** | IAB RF & Conformance | In-band half-duplex TDD OTA timing accuracy (`±1.5 µs` target / `±3 µs` spec), TX/RX guard switching | `ocudu/lib/ru`, `duranta/radio/USRP` | OTA Hardware Verification |
| **TS 23.501 / 24.501** | 5GS & NAS | §5.34 (IAB / Mobile IAB auth & OAM vs F1 IP separation) | `duranta/openair3/NAS`, `open5gs` | Integration + ZMQ |
| **TS 33.501** | **5G Security** | §16 / NDS/IP IPsec (IKEv2/ESP `xfrm` for F1-C/F1-U over wireless BH, E1AP PSK) | `ocudu`, `duranta`, `strongSwan`/`xfrm` | Security Integration + OTA |

### Documentation Repository Structure
```text
docs/iab/                                  # Workspace Root (Cross-Repo Master Docs)
├── README.md                              # Architecture overview, operator guide, quickstart
├── requirements.yaml                      # Machine-checked REQ-IAB-* registry
├── spec_traceability_matrix.md            # Generated/verified 3GPP TS -> Code -> Test matrix
├── test_vectors/                          # Shared golden BAP & eLCID binary test vectors
├── architecture/
│   ├── 01_topology_and_dynamic_routing.md # CU-CP graph, multi-hop, Rel-18 inter-donor, NR-DC
│   ├── 02_bap_protocol_design.md          # TS 38.340 state machines, PDUs, flow control, BH RLF
│   ├── 03_colocated_mt_du_ipc.md          # POSIX SHM ring + Control UDS wire spec
│   ├── 04_tdd_multiplexing_and_timing.md  # In-band half-duplex TDD H/S/NA, DCI 2_5, T_delta
│   ├── 05_zmq_virtual_rf_broker.md        # Multi-Node ZMQ RF Broker API & topology scenarios
│   ├── 06_nrdc_dual_parent_design.md      # MCG+SCG dual-parent architecture & TDD constraints
│   └── 07_ota_deployment_and_security.md  # USRP real-time tuning, OTA sync, TS 33.501 IPsec
└── verification/
    ├── test_plan_matrix.md                # Test ID -> REQ-IAB-* mapping
    └── conformance_checklists/            # Human-auditable phase sign-off checklists

src/ocudu/docs/iab/                        # OCUDU internal module & API documentation
src/openairinterface5g/doc/iab/            # Duranta IAB-MT, Rel-18.8.0 ASN.1 & nr_bap docs
```

---

## 6. Phased Implementation Roadmap (10 Milestone-Gated Phases: Phases 0–9)

### Phase 0: Governance, Branching, Duranta Rel-18.8.0 ASN.1 Upgrade, CI & ZMQ RF Broker
- **Coordinated Feature Branches** (never touch `main` or `develop`):
  - Workspace root: `feat/iab-workspace` (from `main`)
  - `src/ocudu`: `feat/iab-rel18` (from `main`)
  - `src/openairinterface5g`: `feat/iab-mt-rel18` (from `develop`)
- **Duranta Rel-18.8.0 NR RRC ASN.1 Upgrade:**
  - Add `openair2/RRC/NR/MESSAGES/ASN.1/nr-rrc-18.8.0.asn1` + `nr-rrc-18.8.0.cmake` and switch `NR_RRC_VERSION` to `18 8 0` in `CMakeLists.txt` (matching OCUDU `v18.8.0` bit-for-bit).
  - Fix any upstream API diffs in existing OAI RRC encoders/decoders and verify full build + existing `test_asn1_msg` CTest suite + baseline Access UE E2E `ping-test`.
- **Test & Traceability Harness:**
  - Add `make test-ocudu` (`-DBUILD_TESTS=ON`, CTest) and `make test-duranta` (`tests` preset w/ ASan).
  - Initialize `docs/iab/` skeleton, `requirements.yaml`, `scripts/verify_traceability.py`, and `scripts/verify_iab_pcap.py` (`tshark`-based IE assertions).
- **Multi-Node C++ ZMQ Virtual RF Broker (`tools/zmq-rf-broker/`):**
  - Arbitrary N DUs × M UEs/MTs, sample-accurate summing, live REST/CLI per-link attenuation (`dB`) and propagation delay matrix, half-duplex TDD zero-padding, unit tests.
- **Exit Gate:** All 3 repos on feature branches; Duranta compiles and passes Access UE E2E `ping-test` on **Rel-18.8.0 ASN.1** routing through `zmq-rf-broker`; `make test-ocudu`, `make test-duranta`, and `verify_traceability.py` pass.

---

### Phase 1: Core BAP Sublayer (TS 38.340) — OCUDU & Duranta
- **OCUDU (`include/ocudu/bap/`, `lib/bap/`):**
  - Strong types (`bap_address_t` 10-bit, `bap_path_id_t` 10-bit, `bap_routing_id_t`, `bh_rlc_ch_id_t` 16-bit).
  - Zero-alloc hot-path Data & Control PDU codecs (Flow Control Feedback per BH-RLC & per Routing ID, Polling, BH RLF Indication, BH RLF Recovery Indication).
  - Dynamic Routing Table + Local Fast Rerouting (§5.2.1.2) + Rel-17 BAP Header Rewriting + Traffic/BH-RLC Mapping Tables + BAP PCAP writer.
- **Duranta (`openair2/LAYER2/nr_bap/`):**
  - Matching `nr_bap_pdu`, `nr_bap_routing`, `nr_bap_mapping`, `nr_bap_entity`, `nr_bap_tun` (`oaibap0` multi-IP TUN + IPv4/IPv6 DSCP/Flow-Label classifier).
- **Cross-Interop Verification:** Shared `docs/iab/test_vectors/bap_pdus.json` verifying byte-identical encode/decode between OCUDU and Duranta + GTest/ASan + BAP PDU fuzzers.
- **Exit Gate:** 100% TS 38.340 unit & fuzz tests pass in both repos; cross-repo golden vector tests pass.

---

### Phase 2: L2 Backhaul Transport — BH-RLC Channels, 2-Octet eLCIDs & IAB MAC CEs (TS 38.322 / 38.321)
- **MAC 2-Octet eLCIDs (`320..65855`) & 1-Octet eLCIDs (`224..319`):**
  - OCUDU: extend `lcid.h`, `dl_sch_pdu_assembler`, `mac_ul_sch_pdu`, and scheduler `logical_channel_system` (incl. Rel-17 extended LCGs).
  - Duranta: refactor fixed `[NR_MAX_NUM_LCID]` arrays in `NR_MAC_UE` + fix hardcoded 3-byte subheader reservation in `nr_mac_rlc_multi_data_req()` to support 4/5-byte 2-octet eLCID subheaders.
- **BH-RLC Channels (TS 38.322):**
  - OCUDU: add `du_ue_bh_rlc_ch` bearer in `du_ue_bearer_manager` wiring RLC AM directly to `lib/bap`.
  - Duranta: refactor `nr_rlc_ue_t` to support `NR_LCID_BH_RLC` (16-bit `BH-RLC-ChannelID-r16` + eLCID) wired directly to `nr_bap` (bypassing PDCP/SDAP), forwarding `max_retx_reached` to RRC/BAP.
- **IAB MAC CEs (TS 38.321 §6.1.3.25–29):** Pre-emptive BSR (`313`), `T_delta` / Case-6 TA (`254`), Desired Guard Symbols (`314`), Provided Guard Symbols (`255`).
- **Exit Gate:** All MAC/RLC/Scheduler unit & fuzz tests pass; zero regression on baseline Access UE E2E `ping-test`.

---

### Phase 3: Control Plane Signaling (NGAP, RRC, F1AP, E1AP) & Stage-1 IAB/mIAB-MT Integration
- **NGAP (OCUDU `lib/ngap/`, `lib/cu_cp/`):** `IAB-Supported` & `Mobile-IAB-Supported` in `NGSetupRequest`; `IAB-Node-Indication` / `Mobile-IAB-Node-Indication` in `InitialUEMessage`; strict `IAB-Authorized` / `Mobile-IAB-Authorized` check (with opt-in `default: false` lab flag for unmodified Open5GS).
- **RRC & Idle Selection (OCUDU `lib/rrc/`, `lib/du/` + Duranta `RRC/NR_UE/`):**
  - SIB1 `iab-Support-r16` & `mobileIAB-Support-r18` broadcast & strict MT cell-selection filtering (`iab-Barred` / `mobileIAB-Barred`).
  - `RRCSetupComplete` (`iab-NodeIndication-r16` / `mobileIAB-NodeIndication-r18`), Rel-18 IAB/mIAB `UECapabilityInformation`, `IABOtherInformation-r16` (`iab-IP-Request` / `Report`).
  - Extend Duranta `nr_rrc_process_reconfiguration` through `v1610`–`v1800` + `CellGroupConfig ext1/ext2` (`bap-Config-r16`, `iab-IP-AddressConfigurationList-r16`, `bh-RLC-ChannelToAddModList-r16`, `IAB-ResourceConfig-r17`).
  - Optional NAS PDU session suppression/separation in `--iab-mt` mode.
- **F1AP & E1AP (OCUDU):** Implement `IAB TNL Address Allocation`, `BAP Mapping Configuration`, `IAB UP Configuration Update`, `mIAB F1 Setup Trigger` / `Outcome Notification`, BH-RLC lists in `UE Context Setup/Mod`, E1AP `IAB UP TNL Address Update`, and CU-UP DSCP/Flow-Label socket marking.
- **Exit Gate:** Strict mock-AMF NGAP tests pass; Duranta IAB-MT dynamically discovers OCUDU Donor-DU over ZMQ, completes Stage-1 auth, and receives dynamic BAP address + F1-C/F1-U TNL IPs + BH-RLC channel (`tshark` PCAP verified).

---

### Phase 4: Dynamic CU-CP Topology & Routing Engine + Donor-DU IP↔BAP Adaptation
- **CU-CP Topology & Routing Manager (`lib/cu_cp/iab/`):**
  - `iab_topology_manager`, `iab_route_calculator` (Dijkstra + disjoint backup paths, cycle prevention, multi-hop BH-RLC mapping synthesis), `iab_integration_routine`, `iab_route_update_routine`.
- **Donor-DU IP↔BAP Adaptation (`lib/du/du_high/iab/`):**
  - Dynamic TNL IP pool allocator + `ocudubap0` TUN/routing bridge forwarding wired Donor-CU-CP (F1-C) & Donor-CU-UP (F1-U) IP packets into BAP/BH-RLC and back.
- **YAML Config & Validators (`apps/units/`):** Complete CLI11 schemas, validators, YAML writers, and translators for `cu_cp.yml`, `cu_up.yml`, and `du_zmq.yml` (`donor_du` vs `iab_du` vs `miab_du`).
- **Exit Gate:** No-RF `du_high_cu` multi-DU integration test verifies dynamic route synthesis across 3+ hops; Donor-DU ↔ Duranta IAB-MT exchange bidirectional IP/SCTP/UDP traffic over wireless BAP on ZMQ.

---

### Phase 5: Colocated IAB-Node SHM/IPC Bus & 1-Hop End-to-End IAB over ZMQ
- **Shared SHM/IPC Library (`docs/iab/architecture/03_colocated_mt_du_ipc.md`):**
  - Zero-copy lock-free POSIX SHM BAP transit rings (`MT→DU`, `DU→MT`) + Unix Domain Control Socket (`MT_READY`, timing sync, H/S/NA, Pre-BSR, BH RLF).
- **OCUDU IAB-DU Mode (`du_role: iab_du`):** Binds F1-C/F1-U dynamically to `oaibap0` IPs received via Control UDS, executes `F1 Setup` over wireless BAP to Donor-CU-CP, and activates its access/backhaul cell.
- **1-Hop ZMQ Stack (`docker-compose.iab-1hop.yml`):** `open5gs` + `ocudu-cu-cp` + `ocudu-cu-up` + `ocudu-donor-du` + `zmq-rf-broker` + `iab-node-1` (Duranta MT + OCUDU DU) + `access-ue-1`.
- **Exit Gate (Major Milestone):** `access-ue-1` attaches to `iab-node-1`, establishes 5G PDU session via Open5GS over wireless F1 backhaul, and passes bidirectional `ping` + `iperf3` + `verify_iab_pcap.py`.

---

### Phase 6: Multi-Hop Chaining (2+ Hops), Dynamic Parent Switching, BH RLF & Flow Control
- **2-Hop ZMQ Stack (`docker-compose.iab-2hop.yml`):** `Donor-DU` ↔ `IAB-Node-1` ↔ `IAB-Node-2` ↔ `Access-UE-2` with ZMQ RF Broker isolation proving `IAB-Node-2` dynamically discovers and attaches to `IAB-Node-1` (never hardcoded).
- **Intra-Donor Dynamic Parent Migration (TS 38.401 §8.16):** Live attenuation sweep in `zmq-rf-broker` migrating `IAB-Node-2` from `Donor-DU` → `IAB-Node-1` (and back) while preserving `Access-UE-2` connectivity.
- **BH RLF Detection, Propagation & Recovery (TS 38.340 §5.4):** Link failure injection → `IAB-Node-1` emits **BH RLF Indication** downstream → local rerouting / **BH RLF Recovery Indication**.
- **BAP Flow Control (TS 38.340 §5.3):** Saturation testing verifying per-BH-RLC & per-Routing-ID Flow Control Feedback throttling.
- **Exit Gate:** Automated ZMQ regression suite passes 2-hop E2E, dynamic parent discovery, live intra-donor migration, BH RLF recovery, and flow control.

---

### Phase 7: Rel-18 Mobile IAB (`mIAB`) & Inter-Donor Migration over XnAP + In-Band Half-Duplex TDD Multiplexing
- **Part A — In-Band Half-Duplex TDD Resource Multiplexing (TS 38.213 §14, TS 38.321, TS 38.473):**
  - CU-CP coordinated H/S/NA schedules via F1AP `gNB-CU Config Update` (`iab_du_cell_res_cfg_tdd_info_s`, `iab_stc_info_s`) and RRC `tdd-UL-DL-ConfigurationDedicated-IAB-MT-r16` / `IAB-ResourceConfig-r17`.
  - OCUDU Scheduler H/S/NA symbol masking + **DCI Format 2_5 (AI-RNTI)** dynamic Soft-resource indication; Duranta IAB-MT PHY/MAC DCI 2_5 decoding → Control UDS → OCUDU IAB-DU Scheduler.
  - **Desired / Provided Guard Symbols MAC CEs** + **Pre-emptive BSR** triggered from colocated OCUDU IAB-DU UL grants/BSRs.
- **Part B — Rel-18 Mobile IAB (`mIAB`) & Inter-Donor Migration (TS 38.401 §8.16, TS 38.423, TS 38.473):**
  - **XnAP Inter-Donor Procedures (OCUDU `lib/xnap/` & `lib/cu_cp/`):** `IAB Transport Migration Management` / `Modification`, `IAB Resource Coordination`, and `mIAB` handover context transfer between **Donor-CU 1 (F1-terminating)** and **Donor-CU 2 (non-F1-terminating)**.
  - **F1-Terminating Anchor & Rel-18 `mIAB` Procedures:** `mIAB F1 Setup Trigger` / `Outcome Notification`, dynamic non-F1-terminating Donor-DU 2 BAP routing + IP forwarding to Donor-CU 1, PCI/RACH collision detection & dynamic cell reconfiguration (`gNB-DU/CU Config Update`), and `mobileIAB-Barred` signaling.
  - **Dual-Donor ZMQ Mobility Stack (`docker-compose.miab-interdonor.yml`):** Mobile IAB-node roams continuously from `Donor-CU 1 / Donor-DU 1` to `Donor-CU 2 / Donor-DU 2` via `zmq-rf-broker` trajectory while serving an active `Access-UE` with zero PDU session drop!
- **Exit Gate:** In-band half-duplex TDD 1-hop/2-hop passes on a single shared Band n78 frequency with measurable Pre-emptive BSR latency reduction; Rel-18 `mIAB` inter-donor migration over XnAP passes live trajectory test with `tshark` XnAP/F1AP/RRC verification.

---

### Phase 8: NR-DC Simultaneous Dual-Parent IAB-MT Backhaul Redundancy (TS 38.401 §6.11.4 / §8.15)
- **OCUDU MN/SN SCG Orchestration (`lib/cu_cp/`, `lib/xnap/`):**
  - Implement NR-DC Secondary Cell Group (`SCG`) lifecycle in `cu_cp` (both intra-donor dual-DU SCG and inter-donor XnAP `S-Node Addition/Modification/Release`), allocating dual BAP addresses / split BAP routes across Master Parent DU (MCG) and Secondary Parent DU (SCG).
- **Duranta IAB-MT Dual-Cell-Group (MCG + SCG) Support:**
  - Refactor `openair2/RRC/NR_UE/rrc_UE.c` (lifting the NSA-only assert at `:1842` and implementing `mrdc-SecondaryCellGroupConfig` at `:1284`), `NR_MAC_UE`, `nr_rlc`, and `nr-ue` PHY scheduling to run concurrent MCG + SCG BH-RLC entities feeding a single unified `MT-BAP` routing table.
  - **In-Band Half-Duplex TDD TDM Coordination:** Partition slots/symbols cleanly across MCG BH, SCG BH, and colocated Child-DU (supporting single-RF half-duplex TDM; also compatible with dual-RF simultaneous TX/RX per Rel-17 `simultaneousRxTx-IAB-MultipleParents-r17`).
- **Instant MCG↔SCG Local BAP Rerouting:**
  - On sudden MCG (or SCG) BH RLF, `MT-BAP` and Donor-DU BAP reroute packets immediately to the surviving Cell Group via alternate `Path ID` + Rel-17 BAP Header Rewriting with zero control-plane outage.
- **Exit Gate:** Dual-parent ZMQ test (`Donor-DU 1` [MCG] + `Donor-DU 2` [SCG] → `IAB-Node` → `Access-UE`) passes load-balanced dual-path throughput AND survives sudden 100% link-cut of either parent with sub-50 ms recovery and zero PDU drop.

---

### Phase 9: Real-Time In-Band Half-Duplex TDD OTA Readiness, Timing Sync & TS 33.501 IPsec Security
- **OTA Timing Alignment (TS 38.213 §4.2 & TS 38.174):**
  - Parent OCUDU DU measures UL arrival and transmits **`T_delta` MAC CE** (Case 1 DL-TX alignment + Rel-17 Case 6/7).
  - Duranta IAB-MT computes $\Delta T_{\text{DU-TX}} = \frac{T_{\text{TA}}}{2} + T_{\Delta}$ and disciplines colocated OCUDU IAB-DU's `lower_phy_baseband_processor` (`sfn0_ref_time` & sample clock) over the Control UDS (plus optional 10 MHz / 1 PPS GPSDO / PTP synchronization).
- **TS 33.501 Commercial Backhaul Security:**
  - Integrate Linux `xfrm` / strongSwan IKEv2 IPsec tunnel mode for F1-C (SCTP) & F1-U (GTP-U) over `oaibap0` ↔ Donor-CU (`ipsec_enabled: true` commercial default; toggleable `false` for raw ZMQ debugging), plus E1AP `IAB PSK Notification` hook.
- **Real-Time Hardening & Determinism Audit:**
  - Zero dynamic allocations / zero mutex blocking on L1/L2/BAP/SHM hot paths; `SCHED_FIFO` RT thread pinning; per-hop BAP forwarding latency histograms (`< 200 µs` target); zero late-TX slot deadlines under sustained load.
- **OTA Hardware-in-the-Loop (HIL) Verification:**
  - Run full OTA conformance suite on SDR hardware (timing error `< ±1.5 µs`, in-band half-duplex TDD BLER/throughput, RF attenuator parent migration & Rel-18 `mIAB` handover, IPsec throughput overhead check, 24-hour soak test).
- **Exit Gate:** 100% `REQ-IAB-*` requirements marked `VERIFIED` by `verify_traceability.py`, signed-off human conformance checklists, commercial OTA validation report, and clean, bisectable PR histories across all 3 repos.

---

## 7. Multi-Repo Git & Atomic Commit Governance

- **Branches:** `feat/iab-workspace` (root), `feat/iab-rel18` (`src/ocudu`), `feat/iab-mt-rel18` (`src/openairinterface5g`). Never commit to `main` or `develop`.
- **Atomic Commit Granularity:** ~100–400 LOC per commit (1 logical feature + its GTest + its `requirements.yaml` / doc update).
- **Pre-Commit Quality Gates:**
  - OCUDU: `clang-format`, `clang-tidy`, `reuse lint` (SPDX headers), `ctest -L <module>`.
  - Duranta: `clang-format` (132-col), `ctest` under ASan (`tests` preset).
  - Workspace: `scripts/verify_traceability.py`, LF line endings, `yamllint`.
- **Mandatory Commit Trailer Format:**
  ```text
  <scope>(<repo>): <concise imperative summary>

  <Brief rationale and 3GPP design notes.>

  3GPP-Spec: TS 38.340 §6.2.2, §5.2.1.2
  Req-ID: REQ-IAB-BAP-001
  Verified-By: bap_pdu_test, bap_routing_test
  ```
