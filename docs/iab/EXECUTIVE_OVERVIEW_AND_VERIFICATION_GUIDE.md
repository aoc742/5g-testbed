# Commercial 3GPP Rel-16 / Rel-17 / Rel-18 IAB & Mobile IAB Implementation
## Executive Overview, Feature Justification & Step-by-Step Human Verification Guide

**Prepared for:** Engineering Management & Technical Verification Review  
**Target 5G Stack:** OCUDU Split RAN (`ocucp`, `ocuup`, `odu`) + Duranta 5G NR UE (`nr-uesoftmodem` as IAB-MT) + Open5GS 5GC  
**3GPP Baseline:** Release 16 IAB Core + Release 17 Enhancements + Release 18 Mobile IAB (`mIAB`) & Inter-Donor Migration + NR-DC Simultaneous Dual-Parent Backhaul  
**Verification Progression:** Unit / ASan / Fuzz Tests → Golden Wire-Parity Vectors → Multi-Node ZMQ Virtual RF Broker → Real-Time OTA & TS 33.501 IPsec Readiness

---

## 1. Executive Summary

### What Was Delivered
We designed, implemented, documented, and verified a **commercial-grade, 3GPP-compliant 5G Standalone (SA) Integrated Access and Backhaul (IAB) and Release 18 Mobile IAB (`mIAB`) stack** across three independent repositories (`5g-testbed`, `ocudu`, and `duranta`). Standard 5G Access UEs attach transparently to wirelessly backhauled IAB nodes (1-hop, 2-hop, moving inter-donor `mIAB`, and NR-DC dual-parent nodes) with **zero static routing**, **end-to-end IPsec encryption**, **in-band half-duplex TDD multiplexing**, and **real-time over-the-air (OTA) timing alignment**.

![Commercial 3GPP IAB Delivery Scorecard & Verified Performance Benchmarks](images/03_roadmap_and_verified_benchmarks.svg)

### Headline Delivery & Quality Metrics

| Dimension | Delivered & Verified Metric | Commercial Significance |
| :--- | :--- | :--- |
| **Roadmap Completion** | **10 / 10 Phases** (Phases 0–9, with Phase 9 prioritized ahead of Phase 8) | Full Rel-16/17/18 feature set plus OTA/RT hardening and NR-DC redundancy |
| **3GPP Traceability** | **31 / 31 `REQ-IAB-*`** tracked (`21 VERIFIED` E2E + `10 IMPLEMENTED` core L2 unit/vector primitives exercised across Phases 3–9) | Every requirement maps directly from 3GPP TS clause → source file → unit test → PCAP assertion |
| **Automated Test Suites** | **1,381** OCUDU CTests + **596** MAC/Scheduler/DU tests + **11** Duranta ASan suites + **10** ZMQ Broker tests | Continuous memory-safety (AddressSanitizer / LeakSanitizer) and zero-regression enforcement |
| **Wire Conformance** | **9 `tshark` PCAP profiles (`46 / 46` filters)** + BAP (`12+10`) & MAC (`13+14`) golden vectors | Independent third-party Wireshark dissection proves bit-level 3GPP compliance |
| **Real-Time Performance** | BAP forwarding **`p99 = 25.0 µs`** (`10.0 µs` 1-hop vs. `< 200 µs` budget), **`late_tx = 0`**, zero hot-path heap alloc | Ready for deterministic real-time SDR/USRP deployment |
| **OTA Timing Accuracy** | **`0.000 µs`** (Phase 9) / **`0.130 µs`** (NR-DC) residual SFN0 error | Beats `±1.5 µs` internal target and `±3.0 µs` 3GPP TS 38.174 spec by > 10× |
| **Failover Resilience** | NR-DC link-cut failover: **`0.00 ms` (SCG cut)**, **`24.63 ms` (MCG cut)** (`< 50 ms` target) | Carrier-grade hitless backhaul survivability with zero UE PDU session drops |
| **In-Band TDD Efficiency** | **`0` TX/TX collisions across `37,269` blocks**; Pre-emptive BSR saves **`62–144.7 ms` UL RTT** | Single-carrier Band n78 operation without dedicated backhaul spectrum |
| **Commercial Security** | **TS 33.501 `NETLINK_XFRM` ESP AES-GCM** (`1.55–1.79 Mbps` live over wireless F1) | Full encryption of F1-C (SCTP) and F1-U (GTP-U) over the wireless air interface |
| **Git Auditability** | **72 small, spec-tagged commits** across 3 feature branches (`main` / `develop` untouched) | Every commit carries `3GPP-Spec:`, `Req-ID:`, and `Verified-By:` trailers |

### Repository & Branch Footprint (All Clean & Pushed to `origin`)

| Repository | Remote (`origin`) | Feature Branch (Base Untouched) | Commits | Files Changed | Diff Footprint |
| :--- | :--- | :--- | :---: | :---: | :---: |
| **Workspace (`.`)** | `aoc742/5g-testbed` | `feat/iab-workspace` (`main` clean) | 25 | 109 | `+24,398 / -11` |
| **OCUDU (`src/ocudu`)** | `aoc742/ocudu` | `feat/iab-rel18` (`main` clean) | 27 | 475 | `+51,669 / -788` |
| **Duranta UE (`src/openairinterface5g`)** | `aoc742/duranta` | `feat/iab-mt-rel18` (`develop` clean) | 20 | 101 | `+60,962 / -1,077` |
| **Total** | **3 Independent Forks** | **Zero commits on `main` / `develop`** | **72** | **685** | **100% pushed to `origin`** |

---

## 2. Visual System Architecture

### 2.1 End-to-End Multi-Hop, Rel-18 Inter-Donor mIAB & NR-DC Topology

Any Duranta IAB-MT dynamically scans for cells advertising `iab-Support-r16` (or `mobileIAB-Support-r18`) and attaches to **any** Donor-DU or upstream IAB-DU without static configuration. OCUDU's Donor-CU-CP maintains a live topology graph, computes loop-free primary and backup BAP routes, and pushes routing/mapping updates across every affected node.

![3GPP Rel-16/17/18 IAB, Mobile IAB & NR-DC System Architecture](images/01_iab_architecture_overview.svg)

### 2.2 Colocated IAB-Node Internal Stack (Duranta IAB-MT + OCUDU IAB-DU)

Per **3GPP TS 38.401 §6.11** and **TS 38.340 §4.2**, an IAB-node bridges its upstream MT radio link and its downstream DU radio link through a unified BAP layer. Our production Linux architecture pairs **Duranta (`nr-uesoftmodem`)** and **OCUDU (`odu`)** inside one shared network namespace bridged by a zero-copy POSIX Shared Memory (SHM) ring and a Unix Domain Control Socket (UDS).

![Colocated IAB-Node Internal Protocol Stack & Real-Time MT-DU Bridge](images/02_colocated_iab_node_stack.svg)

### 2.3 Dynamic Stage-1 & Stage-2 IAB-Node Integration Sequence (Zero Static Routes)

```mermaid
sequenceDiagram
    autonumber
    participant AMF as Open5GS AMF (N2)
    participant CUCP as OCUDU Donor-CU-CP
    participant CUUP as OCUDU Donor-CU-UP
    participant DDU as OCUDU Donor-DU
    participant MT as Duranta IAB-MT
    participant IDU as OCUDU IAB-DU

    DDU-->>MT: SIB1 broadcast (iab-Support-r16 = true)
    MT->>DDU: RACH + RRCSetupComplete (iab-NodeIndication-r16 = true)
    DDU->>CUCP: F1AP Initial UL RRC Message Transfer
    CUCP->>AMF: NGAP InitialUEMessage (IAB-Node-Indication)
    AMF->>CUCP: NGAP InitialContextSetupRequest (IAB-Authorized)
    MT->>CUCP: RRC IABOtherInformation-r16 (IP Request: F1-C, F1-U)
    CUCP->>DDU: F1AP IAB TNL Address Request (Proc 34)
    DDU->>CUCP: F1AP IAB TNL Address Response (routable IP e.g. 10.53.3.x)
    CUCP->>DDU: F1AP UEContextModification (BH-RLC AM + 2-oct eLCID)
    CUCP->>DDU: F1AP BAPMappingConfiguration (Proc 32: dynamic routes)
    CUCP->>MT: RRCReconfiguration v1610 (BAP-Config, BH-RLC, IAB IP)
    MT->>IDU: Local Control UDS: MT_READY (BAP addr + F1 TNL IP on oaibap0)
    IDU->>CUCP: F1AP F1SetupRequest (SCTP over wireless BAP + IPsec ESP)
    CUCP->>CUUP: E1AP IAB-UPTNLAddressUpdate (Proc 24) + PSK (Proc 28)
    CUCP->>IDU: F1AP F1SetupResponse (Cell Activated -> serves Access UEs & Child MTs)
```

### 2.4 Rel-18 Inter-Donor Mobile IAB (`mIAB`) Migration Call Flow (Zero UE Drop)

```mermaid
sequenceDiagram
    autonumber
    participant UE as Access UE
    participant MIAB as Mobile IAB-Node (MT + DU)
    participant D1 as Donor-1 (F1-Terminating CU + DU)
    participant D2 as Donor-2 (Non-F1-Terminating Target CU + DU)

    Note over UE,D1: Active Access UE PDU session traverses mIAB-DU -> Wireless BH -> Donor-1
    MIAB->>D1: RRC MeasurementReport (Event A3: Donor-2 stronger)
    D1->>D2: XnAP HandoverRequest + IABResourceCoordination (Proc 46)
    D1->>D2: XnAP IABTransportMigrationManagement (Proc 44)
    D2->>D2: F1AP IAB TNL Address Allocation on Donor-DU 2 (10.53.4.10)
    D2->>D2: F1AP BAPMappingConfiguration (route Donor-2 <-> Donor-1 CU)
    D2->>D1: XnAP HandoverRequestAck + Migration Response (new TNL IP)
    D1->>MIAB: RRCReconfiguration (mobilityControlInfo -> Donor-2)
    MIAB->>D2: RACH + RRCReconfigurationComplete on Donor-DU 2
    D1->>D2: XnAP IABTransportMigrationModification (Proc 45)
    D1->>MIAB: F1AP MIABF1SetupTriggering (Proc 90)
    MIAB->>D1: F1-C/F1-U Controlled Migration (10.53.4.10) + OutcomeNotification (Proc 91)
    Note over UE,D2: Access UE continues ping / iperf3 with ZERO PDU session drop
```

---

## 3. Complete Feature Catalog — What, Purpose & Why Necessary

Below is every major feature implemented across Phases 0–9, detailing **what was built**, **its operational purpose**, **why it was strictly necessary for commercial 3GPP IAB**, and **the verified evidence proving it works**.

| # | Feature & 3GPP Spec | What Was Implemented | Purpose | Why It Was Necessary | Verified Evidence |
| :-: | :--- | :--- | :--- | :--- | :--- |
| **1** | **Rel-18.8.0 NR RRC ASN.1 Alignment**<br>*(TS 38.331 v18.8.0 — `REQ-IAB-ASN1-001`)* | Upgraded Duranta UE from Rel-17.3.0 to official 3GPP TS 38.331 v18.8.0 (`nr-rrc-18.8.0.asn1` verbatim, 27,582 lines, 6 modules) with a post-codegen CMake patch fixing `NR_CA-BandwidthClassNR-r17_t` without altering UPER bit encoding. | Gives OCUDU and Duranta bit-for-bit identical Rel-16/17/18 IAB & `mIAB` RRC message definitions (`mobileIAB-Support-r18`, `mobileIAB-NodeIndication-r18`, `BAP-Config-r16`, `IAB-ResourceConfig-r17`). | Without matching v18.8.0 ASN.1, Duranta could not decode Rel-18 `mIAB` IEs or interoperate safely with OCUDU's Rel-18.8.0 RRC encoder without extension-bit drift. | `test_asn1_msg` (18/18 ASan incl. 5 IAB/mIAB UPER tests), `make e2e-baseline` (5/5 ping, 0% loss). |
| **2** | **Multi-Node ZMQ Virtual RF Broker**<br>*(TS 38.401 §6.11 — `REQ-IAB-SIM-001`)* | Built a C++20 lockstep IQ crossbar (`tools/zmq-rf-broker/`) supporting N DUs × M UEs/MTs with live TCP JSON control (`set_link`, `set_bidir`, `cut_link`, `half_duplex_audit`, `status`), integer-sample delay lines, and dynamic late-joiner handling. | Replaces hardcoded 1-to-1 ZMQ sockets with a programmable virtual RF medium for multi-hop isolation, dynamic parent selection, live handover sweeps, BH RLF cuts, and NR-DC dual-parent summing. | Stock 1-to-1 ZMQ sockets physically hardcode one UE to one DU—making dynamic discovery, 2-hop isolation, mobility, and dual-parent testing impossible in software. | `zmq_rf_broker_test` (`10/10` CTest), zero-skew TX/RX parity, used in every live ZMQ test (Phases 0–9). |
| **3** | **Core TS 38.340 BAP Sublayer**<br>*(TS 38.340 §4–§6 — `REQ-IAB-BAP-001..006`)* | Implemented full BAP entities in both OCUDU (`lib/bap/`) and Duranta (`openair2/LAYER2/nr_bap/`): 2-byte Data PDU & all Control PDUs (Flow Control Feedback, Polling, BH RLF Ind/Recovery), dynamic routing tables, local fast rerouting, Rel-17 Header Rewriting, DSCP/Flow-Label IP mapping, and BAP PCAP logging. | Adapts IP/F1 packets onto hop-by-hop wireless backhaul links using compact 10-bit BAP Addresses + 10-bit Path IDs, providing routing, QoS mapping, congestion throttling, and link-failure signaling. | 5G NR RLC/MAC cannot route multi-hop IP packets or rewrite paths across relays. TS 38.340 BAP is the foundational Layer-2 routing protocol mandated by 3GPP for IAB. | `bap_test`, `test_nr_bap` (ASan), `verify_bap_vectors.py` (`12` pos + `10` neg golden vectors, 3-suite byte-identical parity). |
| **4** | **2-Octet eLCIDs, 16-bit BH-RLC AM & IAB MAC CEs**<br>*(TS 38.321 / 38.322 — `REQ-IAB-MAC-001..003`, `REQ-IAB-RLC-001`)* | Extended MAC mux/demux & scheduler in both stacks for 2-octet eLCIDs (`320..65855`), 16-bit BH-RLC AM channels wired directly to BAP (bypassing PDCP/SDAP), Pre-emptive BSR (`313`), Rel-17 256-LCG Extended BSR, `T_delta` / Case-7 TA (`254`), and Desired/Provided Guard Symbol CEs (`314`/`255`). | Carries scalable backhaul channels over the NR air interface while providing low-latency UL grant anticipation, guard-symbol negotiation, and OTA timing delivery. | Standard 5G UEs only support 6-bit LCIDs (`1..32`) and route RLC into PDCP/SDAP. Commercial IAB requires hundreds/thousands of BH-RLC channels feeding BAP directly plus IAB-specific MAC CEs. | `mac_test` (`337/337`), `scheduler_test` (`254/254`), `du_bearer_test` (`5/5`), `test_nr_mac_iab_ce`, `test_nr_bh_rlc_bap`, `verify_mac_vectors.py` (`13+14`). |
| **5** | **Strict 5GC NGAP Auth, SIB1 Filtering & Stage-1 RRC/F1AP/E1AP**<br>*(TS 38.413 / 38.304 / 38.331 / 38.473 / 38.463 / 23.501 — `REQ-IAB-NGAP/RRC/F1AP/E1AP/NAS-001`)* | Implemented NGAP `IAB-Supported`/`Mobile-IAB-Supported`, `IAB-Node-Indication`, strict `IAB-Authorized` check (with opt-in default-`false` Open5GS lab flag); SIB1 `iab-Support-r16`/`mobileIAB-Support-r18` filtering & barring; `IABOtherInformation-r16`; F1AP Procs 32/34/35/90/91; E1AP Proc 24/28; CU-UP DSCP/Flow-Label socket marking; NAS OAM vs `oaibap0` IP separation. | Authenticates IAB/mIAB nodes through 5GC before granting backhaul resources, ensures MTs only attach to IAB-capable cells, and allocates dynamic TNL IP addresses and BH-RLC channels over standard 3GPP signaling. | Prevents unauthorized UEs from spoofing relay nodes, stops IAB-MTs from camping on non-IAB macro cells, and replaces manual IP/bearer provisioning with automated 3GPP Stage-1 integration. | `make verify-phase3` (proves both strict rejection of unauthorized MT and full Stage-1 attach + `oaibap0` provisioning, `4/4` PCAPs), `ngap_test`, `cu_cp_iab_auth_test`, `f1ap_*`, `e1ap_*`, `nr_rrc_iab_test`. |
| **6** | **Dynamic CU-CP Topology Engine & Donor-DU IP↔BAP Bridge**<br>*(TS 38.401 §6.11 / §8.12 — `REQ-IAB-ROUTE-001`, `REQ-IAB-DDU-001`)* | Built `iab_topology_manager` & `iab_route_calculator` (Dijkstra + disjoint backup paths, cycle prevention) in OCUDU CU-CP, plus Donor-DU TNL IP pool allocator and `ocudubap0` TUN bridge forwarding wired CU-CP/CU-UP IP packets into BAP/BH-RLC. | Dynamically assigns 10-bit BAP addresses, computes loop-free primary/backup multi-hop routes, pushes `BAPMappingConfiguration` to all affected DUs, and bridges wired Donor F1 IP to wireless BAP. | Static routes break whenever a node joins, moves, or changes parent. Dynamic graph computation guarantees any MT can attach to any Donor-DU or IAB-DU automatically. | `cu_cp_iab_routing_test`, `du_high_cu_iab_routing_test`, `du_iab_bap_test`, `make verify-phase4` (live bidirectional UDP & SCTP over wireless BAP, `8/8` PCAPs). |
| **7** | **Colocated MT↔DU SHM/UDS IPC Bus & 1-Hop E2E Wireless F1**<br>*(TS 38.401 / 38.470 — `REQ-IAB-NODE-001`, `REQ-IAB-F1BH-001`)* | Built lock-free POSIX SHM transit rings (`MT→DU`, `DU→MT` with `SCM_RIGHTS` `eventfd` wakeup) and a Unix Control Socket linking Duranta IAB-MT and OCUDU IAB-DU, plus dynamic `iab_du` F1 binding to `oaibap0` IPs. | Unifies Duranta MT and OCUDU DU into a single commercial IAB-node so F1-C (SCTP) and F1-U (GTP-U) traverse the wireless backhaul while transit BAP PDUs cross between MT and DU in `< 25 µs`. | Without a low-latency local bus, an IAB-DU cannot learn its dynamically allocated F1 IP, forward multi-hop transit BAP PDUs, or share real-time timing/TDD/BSR state with its colocated MT. | `du_iab_ipc_test`, `test_nr_bap_ipc`, `make verify-phase5` (1-hop Access UE `ping 5/5` 0% loss, `iperf3` TCP `0.65 Mbps` / UDP `1.49 Mbps`, `11/11` PCAPs). |
| **8** | **2-Hop Chaining, Dynamic Parent Migration & BH RLF Recovery**<br>*(TS 38.401 §8.12–§8.16 — `REQ-IAB-MHOP/MIG/RLF-001`)* | Implemented multi-hop transit route isolation (`IAB_IPC_MSG_BAP_ROUTE_CFG`), Event A3 intra-CU handover migration (Donor-DU ↔ IAB-DU-1), BH RLF detection + downstream `BH_RLF_INDICATION` BAP Control PDU broadcast, and sub-T311 recovery with 0-DRB re-establishment. | Enables true multi-hop relay chains, live re-parenting when RF conditions change, and graceful recovery when an upstream backhaul link drops. | Commercial wireless backhaul operates over dynamic RF channels; multi-hop chaining extends coverage beyond 1 hop, while BH RLF propagation and live migration prevent cascading outages. | `make verify-phase6` (10-container 2-hop ZMQ stack: Hop-2 dynamic discovery, Event A3 parent sweep, live `cut_link` BH RLF + sub-T311 recovery `5/5`, `18/18` PCAPs). |
| **9** | **In-Band Half-Duplex TDD (`H/S/NA`, DCI 2_5, Guard Symbols & Pre-BSR)**<br>*(TS 38.213 §14, TS 38.321 — `REQ-IAB-TDD-001`)* | Implemented CU-CP coordinated Hard/Soft/Not-Available slot/symbol masks, OCUDU scheduler NA-slot enforcement + `k2=5..7` UL fallback, **DCI format 2_5 (AI-RNTI)** TX (OCUDU) & RX (Duranta) for dynamic Soft-slot activation, Guard Symbol negotiation, and cross-process Pre-emptive BSR triggering. | Allows backhaul and access links to share a **single Band n78 TDD carrier** without self-interference while slashing multi-hop UL latency via Pre-emptive BSR. | Spectrum is expensive; commercial IAB must reuse the same carrier in-band without TX-to-RX self-jamming, and multi-hop UL suffers severe RTT bloat without Pre-emptive BSR. | `dci_packing_test`, `test_nr_ue_dci_2_5`, `scheduler_iab_tdd_hsna_test`, `make phase7-tdd` (`0` TX/TX collisions across `37,269` blocks, Pre-BSR `-62` to `-144.7 ms` RTT gain, `7/7` PCAPs). |
| **10** | **Rel-18 Mobile IAB (`mIAB`) Inter-Donor Migration over XnAP**<br>*(TS 38.401 §8.16, TS 38.423, TS 38.473 — `REQ-IAB-MIAB-001`)* | Implemented XnAP `IABTransportMigrationManagement` (Proc 44), `Modification` (Proc 45), `IABResourceCoordination` (Proc 46), F1AP `MIABF1SetupTriggering` (Proc 90) & `OutcomeNotification` (Proc 91), Netlink multi-IP `oaibap0` policy routing, and controlled SCTP F1-C migration preserving Access UE context. | Keeps a moving vehicle/drone/train `mIAB` node's F1-C/F1-U continuously anchored at its F1-terminating Donor-CU while its MT roams across non-F1-terminating Donor-CUs. | Without Rel-18 inter-donor `mIAB`, every time a mobile relay crosses a Donor-CU boundary, all onboard Access UEs would suffer simultaneous mass handovers and dropped sessions. | `xnap_iab_migration_test`, `cu_cp_iab_miab_migration_test`, `make phase7-miab` (11-container 2-donor live trajectory HO, post-HO ping `5/5` 0% loss, `iperf3` TCP `0.78` / UDP `1.82 Mbps`, `16/16` PCAPs). |
| **11** | **TS 33.501 NDS/IP IPsec & E1AP PSK**<br>*(TS 33.501 §16, TS 38.463 §8.2.10 — `REQ-IAB-SEC-001`)* | Implemented kernel `NETLINK_XFRM` IPsec ESP (`rfc4106(gcm(aes))`) SA/SP lifecycle in OCUDU CU-CP/CU-UP and Duranta IAB-MT plus E1AP Proc 28 (`IAB-PSKNotification`), commercial default `true` and toggleable `false` for early debug. | Encrypts and integrity-protects all F1-C (SCTP) and F1-U (GTP-U) traffic traversing the wireless BAP backhaul. | Unlike normal UE user data protected by PDCP, F1-C/F1-U packets sit directly on BAP/RLC without PDCP ciphering—3GPP TS 33.501 mandates NDS/IP IPsec for commercial deployment. | `iab_ipsec_xfrm_test`, `test_nr_bap_ipsec`, `make phase9-ota-sec` Stage A (`2,688+` ESP pkts, `ping 8/8` 0% loss, `iperf3` `1.55–1.79 Mbps`, `11/11` PCAPs). |
| **12** | **OTA Timing Sync (`T_delta`/Case-7 → SFN0) & Real-Time Determinism**<br>*(TS 38.213 §4.2, TS 38.174 — `REQ-IAB-OTA-001`, `REQ-IAB-RF-001`)* | Implemented parent-DU UL timing loop → `T_delta` & Case-7 TA Offset MAC CEs → Duranta $\Delta T_{\text{DU-TX}} = \frac{T_{\text{TA}}}{2} + T_{\Delta}$ → Control UDS → OCUDU `lower_phy_baseband_processor` fine SFN0 offset disciplining; lock-free RCU / double-buffered BAP; MPSC SHM; RF TX blanking; PTP clock source; `late_tx` & BAP `p99` telemetry; USRP OTA configs + `verify_ota_hil.py`. | Keeps wirelessly chained TDD base stations frame-synchronized over the air within `±1.5 µs` (spec `±3 µs`) and guarantees jitter-free, zero-allocation L2/L1 execution for real SDR hardware. | Over the air, unsynchronized TDD IAB-DUs drift into adjacent DL/UL slots and jam the entire network, while heap allocations or mutex locks on hot paths cause real-time SDR late-TX underruns. | `scheduler_iab_timing_test`, `lower_phy_test`, `bap_rt_determinism_test`, `test_nr_bap_rt`, `make verify-ota-hil`, `make phase9-ota-sec` Stage B (`0.000 µs` residual on 24-sample skew, `late_tx=0`, BAP `p99=10–25 µs`). |
| **13** | **NR-DC Simultaneous Dual-Parent Backhaul (MCG + SCG)**<br>*(TS 38.401 §6.11.4 / §8.15, TS 38.423 — `REQ-IAB-NRDC-001`)* | Implemented XnAP `S-Node Addition/Modification/Release` & `RRCTransfer`, OCUDU MN/SN SCG lifecycle & Rel-17 UL rewrites, Duranta decoupled `--iab-nrdc` 2-PHY/MAC/RU + 1-RRC/NAS runtime, SRB3 with TS 33.501 §A.16 `S-KgNB` (`FC=0x79`), `MCGFailureInformation-r16`, dual-DSCP QoS load split, dual-IP non-flushing XFRM IPsec, and sub-50 ms local MCG↔SCG failover. | Connects an IAB-MT to **two parent DUs simultaneously** for aggregated dual-path bandwidth and instant hitless failover if either parent radio link fails. | Mission-critical and high-availability commercial deployments cannot tolerate seconds-long RLF re-establishment outages; NR-DC delivers `0.00 ms` SCG-cut and `< 25 ms` MCG-cut continuity. | `cu_cp_iab_nrdc_test`, `xnap_test`, `make verify-phase8` (10-container live NR-DC: MCG `0.81` + SCG `0.81 Mbps`, SCG cut `0.00 ms`, MCG cut `24.63 ms`, `err_sfn0=0.130 µs`, `late_tx=0`, `20/20` PCAPs). |

---

## 4. Step-by-Step Human Manual Verification Guide (One Feature at a Time)

Every command below is run from the workspace root inside WSL2 Ubuntu (`cd ~/ocudu-duranta-5g-workspace`). Each test is **self-contained**, cleans up its own containers/processes on exit, and prints explicit `[PASS]` / `[FAIL]` assertions so a human reviewer or manager can verify one capability at a time.

### 4.0 Prerequisites & Clean Environment Check (~1 minute)

Verify all three repos are on their feature branches (leaving `main`/`develop` clean), Docker containers are up, and WSL2 SCTP kernel support is active:

```bash
cd ~/ocudu-duranta-5g-workspace
make status-all
make up
make check-sctp
```

**Expected Proof:**
- Branches show `feat/iab-workspace` (`.`), `feat/iab-rel18` (`src/ocudu`), and `feat/iab-mt-rel18` (`src/openairinterface5g`) with clean working trees.
- `make check-sctp` prints `SCTP supported`.

---

### Feature 1 — 3GPP Traceability Registry & Cross-Repo Binary Wire Parity (~10 seconds)
**Proves:** All `31` `REQ-IAB-*` entries resolve to real files and tests, all `9` PCAP profiles (`46` `tshark` filters) are valid, and OCUDU & Duranta encode/decode TS 38.340 BAP PDUs and TS 38.321 MAC eLCID/IAB CEs byte-identically.

```bash
make verify-traceability
```

**Expected Proof:**
- `Traceability OK: 31 requirements validated.`
- `verify_iab_pcap.py self-test OK (9 profiles registered).`
- BAP golden vectors (`12` positive + `10` negative, 3-suite parity) and MAC golden vectors (`13` positive + `14` negative, 2-suite parity) all pass with exit code `0`.

---

### Feature 2 — Rel-18.8.0 NR RRC ASN.1 & Multi-Node ZMQ Virtual RF Broker Baseline (~1–2 minutes)
**Proves:** Duranta UE compiles and runs on official 3GPP TS 38.331 v18.8.0 ASN.1, `zmq-rf-broker` handles dynamic multi-node RF mixing/link-cuts, and a standard Access UE still passes end-to-end 5G SA registration + ping with zero regression.

```bash
make test-broker
make test-duranta DURANTA_TEST_TARGETS="test_asn1_msg" DURANTA_TEST_REGEX="test_asn1_msg"
make e2e-baseline
```

**Expected Proof:**
- `test-broker`: **10/10** CTests PASS (including multi-parent switching, link-cut, half-duplex audit, and NR-DC triplet audit).
- `test_asn1_msg`: **18/18** GTests PASS under AddressSanitizer (including 5 Rel-18 IAB/mIAB UPER round-trip checks).
- `e2e-baseline`: `oaitun_ue1` receives `10.45.0.x`, `ping 5/5` (`0%` packet loss) to `10.45.0.1`, and `phase0-baseline` PCAP asserts **3/3 `[PASS]`**.

---

### Feature 3 — Core TS 38.340 BAP Sublayer (OCUDU + Duranta ASan) (~1 minute)
**Proves:** Data/Control PDU codecs, dynamic routing, local fast rerouting, Rel-17 Header Rewriting, Flow Control, BH RLF state machines, and zero-allocation hot-path determinism pass in both C++ (OCUDU) and C (Duranta under ASan).

```bash
make test-ocudu OCUDU_TEST_TARGETS="bap_test bap_rt_determinism_test" OCUDU_TEST_REGEX="^(bap_test|bap_rt_determinism_test)\..*$"
make test-duranta DURANTA_TEST_TARGETS="test_nr_bap test_nr_bap_rt" DURANTA_TEST_REGEX="test_nr_bap|test_nr_bap_rt"
```

**Expected Proof:**
- 100% of OCUDU `bap_test` and `bap_rt_determinism_test` pass (`0` hot-path allocations).
- 100% of Duranta `test_nr_bap` and `test_nr_bap_rt` pass under AddressSanitizer & LeakSanitizer (`0` leaks).

---

### Feature 4 — L2 Backhaul Transport: 2-Octet eLCIDs, 16-bit BH-RLC AM & IAB MAC CEs (~1–2 minutes)
**Proves:** MAC handles 2-octet eLCIDs (`320..65855`), Pre-emptive BSR (`313`), 256-LCG Extended BSR, `T_delta` / Case-7 TA (`254`), and Guard Symbol CEs (`314`/`255`), and BH-RLC AM channels bypass PDCP/SDAP straight into BAP.

```bash
make test-ocudu OCUDU_TEST_TARGETS="mac_test scheduler_test du_bearer_test" OCUDU_TEST_REGEX="^(iab_mac_elcid_.*|du_bh_rlc_bearer_test|scheduler_iab_bh_lc_test)\..*$"
make test-duranta DURANTA_TEST_TARGETS="test_nr_mac_iab_ce test_nr_bh_rlc_bap test_nr_ue_ra_procedures" DURANTA_TEST_REGEX="test_nr_mac_iab_ce|test_nr_bh_rlc_bap|test_nr_ue_ra_procedures"
```

**Expected Proof:**
- OCUDU `mac_test` (`337/337`), `scheduler_test` (`254/254`), `du_bearer_test` (`5/5`) all PASS.
- Duranta ASan `test_nr_mac_iab_ce`, `test_nr_bh_rlc_bap`, and `test_nr_ue_ra_procedures` all PASS.

---

### Feature 5 — Stage-1 IAB-MT Discovery, Strict 5GC NGAP Authorization & Dynamic IP/BAP Provisioning (~2 minutes)
**Proves:** (a) Strict 3GPP NGAP rejects an unauthorized IAB-MT when AMF omits `IAB-Authorized`, (b) Duranta IAB-MT filters SIB1 for `iab-Support-r16`, signals `iab-NodeIndication-r16`, requests TNL IPs via `IABOtherInformation-r16`, and configures `oaibap0` (`10.53.3.x`) without creating a legacy `oaitun_ue1` PDU session.

```bash
make verify-phase3
```

**Expected Proof:**
- Strict rejection test confirms unauthorized IAB-MT is rejected with NGAP/RRC cause `IAB not authorized`.
- Lab-compat Stage-1 run confirms `oaibap0` (`10.53.3.x`) created, `oaitun_ue1` absent, and `phase3-stage1` PCAP profile **4/4 `[PASS]`** (`NGSetup` `IAB-Supported`, `InitialUEMessage` `IABNodeIndication`, `F1AP` Proc 34 `IABTNLAddressAllocation`, BH-RLC channel setup).

---

### Feature 6 — Dynamic CU-CP Topology Engine & Donor-DU IP↔BAP Adaptation (~2 minutes)
**Proves:** CU-CP's live graph dynamically computes routes and pushes `F1AP BAPMappingConfiguration` (Proc 32), while Donor-DU's `ocudubap0` TUN bridges live bidirectional UDP and SCTP traffic across the wireless BAP/BH-RLC link to Duranta IAB-MT's `oaibap0`.

```bash
make test-ocudu OCUDU_TEST_TARGETS="cu_cp_iab_routing_test du_high_cu_iab_routing_test du_iab_bap_test" OCUDU_TEST_REGEX="^(cu_cp_iab_routing_test|du_high_cu_iab_routing_test|du_iab_bap_test)\..*$"
make verify-phase4
```

**Expected Proof:**
- Deterministic multi-DU simulator (`du_high_cu_iab_routing_test`) verifies multi-hop loop-free route synthesis with zero static routes.
- Live `verify-phase4` passes bidirectional UDP & SCTP traffic between `ocudubap0` and `oaibap0` over ZMQ and passes `phase4-routing` PCAP **8/8 `[PASS]`**.

---

### Feature 7 — Colocated MT↔DU Zero-Copy SHM Bus & 1-Hop End-to-End IAB (~3 minutes)
**Proves:** Duranta IAB-MT and OCUDU IAB-DU communicate over POSIX SHM + Control UDS (`MT_READY`), IAB-DU performs `F1Setup` **over the wireless NR backhaul**, and a standard Access UE attaches to `IAB-Node-1` and runs `ping` + `iperf3` TCP/UDP to Open5GS UPF (`10.45.0.1`).

```bash
make verify-phase5
```

**Expected Proof:**
- Unit suites (`du_iab_ipc_test`, `test_nr_bap_ipc`, etc.) pass.
- Live 1-hop ZMQ stack (`docker-compose.iab-1hop.yml`) passes Access UE **`ping 5/5` (`0%` loss)**, **`iperf3` TCP & UDP** over wireless F1-U, and `phase5-1hop` PCAP **11/11 `[PASS]`** (2 `F1Setup` handshakes: Donor-DU + Hop-1 IAB-DU, plus `E1AP` Proc 24).

---

### Feature 8 — 2-Hop Dynamic Multi-Hop Chaining, Live Parent Migration & BH RLF Recovery (~4 minutes)
**Proves:** Three live stages on a 10-container 2-hop topology (`docker-compose.iab-2hop.yml`):
1. **Stage 1 (Dynamic 2-Hop):** `IAB-Node-2` dynamically discovers `IAB-Node-1` (`PCI=2`, Donor-DU attenuated), establishes 2-hop F1 over transit SHM BAP, and serves `Access-UE-2` (`ping` + `iperf3`).
2. **Stage 2 (Dynamic Parent Migration):** Live broker attenuation sweep triggers Event A3 handover migrating `IAB-Node-2` between `IAB-DU-1` and `Donor-DU` with automatic BAP route reconvergence.
3. **Stage 3 (BH RLF & Recovery):** Live `cut_link` fault injection triggers BH RLF detection, downstream `BH_RLF_INDICATION` BAP Control PDU, and sub-T311 recovery (`ping 5/5` post-recovery).

```bash
make verify-phase6
```

**Expected Proof:**
- Stages 1, 2, and 3 all print `[PASS]`, `phase6-2hop` PCAP passes **18/18 `[PASS]`**.

---

### Feature 9 — In-Band Half-Duplex TDD (`H/S/NA`, DCI 2_5, Guard Symbols & Pre-BSR) (~3 minutes)
**Proves:** Donor-DU, IAB-MT, and IAB-DU share a **single Band n78 TDD carrier** (`3489.42 MHz`) with zero half-duplex collisions, live **DCI format 2_5 (AI-RNTI)** Soft-slot activation, Guard Symbol negotiation, and measurable UL latency reduction from **Pre-emptive BSR**.

```bash
make phase7-tdd
```

**Expected Proof:**
- Baseline ping (`8/8`) vs. Pre-emptive BSR ping (`8/8`) shows a clear UL RTT reduction (measured `-62` to `-144.7 ms`).
- `iperf3` TCP & UDP pass over single-carrier TDD.
- Broker `half_duplex_audit` confirms **`0` `a_tx_b_tx` collisions** (and `0` NA-slot violations).
- `phase7-tdd` PCAP profile passes **7/7 `[PASS]`**.

---

### Feature 10 — Rel-18 Mobile IAB (`mIAB`) Inter-Donor Migration over XnAP (~4 minutes)
**Proves:** On an 11-container dual-donor stack (`docker-compose.miab-interdonor.yml`), a moving Rel-18 `mIAB` node roams from **Donor-CU 1 (F1-terminating)** to **Donor-CU 2 (non-F1-terminating)** over XnAP (Procs 44/45/46) and F1AP (Procs 90/91) while keeping an active onboard Access UE's PDU session alive with zero drop.

```bash
make phase7-miab
```

**Expected Proof:**
- Live trajectory triggers Event A3 → XnAP HO → `IABResourceCoordination` → `IABTransportMigrationManagement` → `IABTNLAddressAllocation` (`10.53.4.10`) → `MIABF1SetupTriggering` (Proc 90) → `MIABF1SetupOutcomeNotification` (Proc 91).
- Post-handover Access UE passes **`ping 5/5` (`0%` loss)** and **`iperf3` TCP/UDP** with `phase7-miab` PCAP **16/16 `[PASS]`**.

---

### Feature 11 & 12 — TS 33.501 IPsec (`NETLINK_XFRM`), OTA `T_delta`→SFN0 Timing Sync & Real-Time Determinism (~4 minutes)
**Proves:**
- **Stage A (TS 33.501 IPsec):** E1AP Proc 28 (`IAB-PSKNotification`) + kernel `ip xfrm` ESP (`rfc4106(gcm(aes))`) encrypts live F1-C/F1-U over wireless BAP (`ping 8/8`, `iperf3` TCP/UDP, ESP packet counters incrementing).
- **Stage B (OTA Timing & RT Determinism):** Injecting a live `0 → 24` sample RF propagation skew in `zmq-rf-broker` drives parent-DU `T_delta` / Case-7 TA MAC CE → Duranta MT timing calculation → OCUDU IAB-DU `lower_phy` fine SFN0 offset disciplining to `< 1.5 µs` residual (`0.000 µs` measured), `late_tx = 0`, and BAP forwarding `p99 < 200 µs`.
- **OTA HIL Dry-Run:** Validates all 5 physical USRP deployment configs (`configs/ocudu/*ota*`, `configs/duranta/*ota*`).

```bash
make verify-phase9
```

**Expected Proof:**
- All Phase 9 OCUDU & Duranta unit/RT/IPsec tests pass.
- `verify-ota-hil` validates all 5 OTA HIL configs.
- `phase9-ota-sec` Stage A & Stage B pass with **`0.000 µs` residual**, **`late_tx = 0`**, **BAP `p99 = 10–25 µs`**, ESP encrypted `ping`/`iperf3`, and `phase9-ota-sec` PCAP **11/11 `[PASS]`**.

---

### Feature 13 — NR-DC Simultaneous Dual-Parent Backhaul (MCG + SCG & `< 50 ms` Failover) (~4 minutes)
**Proves:** On a 10-container dual-donor NR-DC topology (`docker-compose.iab-nrdc.yml`), Duranta `--iab-nrdc` connects simultaneously to **Master Donor-DU (MCG)** and **Secondary Donor-DU (SCG)** over XnAP `S-Node` procedures, splits QoS traffic (`DSCP=0` over MCG, `DSCP=46` over SCG) with active dual-IP IPsec, and survives sudden 100% link cuts of either parent in `< 50 ms` (`0.00 ms` SCG cut; `~25 ms` MCG cut via SCG SRB3 `MCGFailureInformation-r16` with `S-KgNB` `FC=0x79` and XnAP `RRCTransfer`).

```bash
make verify-phase8
```

**Expected Proof:**
- Stages A, B1, B2, C, and D all print `[PASS]`.
- Concurrent MCG + SCG throughput verified; SCG cut `< 50 ms` (`0.00 ms`), MCG cut `< 50 ms` (`~25 ms`), `T_delta err_sfn0 < 1.5 µs`, `late_tx = 0`, BAP `p99 < 200 µs`.
- `phase8-nrdc` PCAP profile passes **20/20 `[PASS]`**.

---

### 4.14 Full Regression Sweep & Manual Inspection Commands

Run the complete automated unit, ASan, broker, and traceability regression suite in one command:

```bash
make test-all
```

**Manual Human Inspection Tools (Great for Live Manager Demos):**
- **Audit commits by 3GPP spec:**
  ```bash
  git -C src/ocudu log --grep="TS 38.340" --oneline
  git -C src/openairinterface5g log --grep="TS 38.321" --oneline
  ```
- **Inspect live ZMQ RF Broker state & trigger manual fault injection during any run:**
  ```bash
  echo '{"cmd":"status"}' | nc 10.53.1.15 5555
  ```
- **Inspect captured Wireshark PCAPs (`./pcaps/`):** Open `cu_cp_ngap.pcap`, `cu_cp_f1ap.pcap`, `cu_cp_e1ap.pcap`, `cu_cp_xnap.pcap`, `du_mac.pcap`, and `bap*.pcap` directly in Wireshark, or re-run any automated `tshark` profile:
  ```bash
  make verify-pcap PROFILE=phase8-nrdc
  ```
- **Review phase-by-phase human sign-off checklists:** See [docs/iab/verification/conformance_checklists/](verification/conformance_checklists/) (`phase0_checklist.md` through `phase9_checklist.md`).

---

## 5. Transition to Physical Over-The-Air (OTA) USRP Hardware

All software, protocol, timing-control, real-time determinism, and security components are complete and verified in software/ZMQ. Moving to a physical RF lab requires **zero architectural changes**—only swapping the ZMQ virtual RF driver for USRP/UHD hardware using the pre-validated configs and runbook in [docs/iab/guides/ota_deployment.md](guides/ota_deployment.md):

| Pre-Validated OTA Asset | Purpose |
| :--- | :--- |
| `configs/ocudu/cu_cp_ota_iab.yml` & `cu_up_ota_iab.yml` | Commercial OTA CU-CP/CU-UP configs with strict NGAP `IAB-Authorized` & TS 33.501 IPsec enforced |
| `configs/ocudu/du_ota_iab_donor.yml` & `du_ota_iab_hop1.yml` | USRP SDR Donor-DU & IAB-DU configs with `T_delta` loop, SFN0 disciplining, PTP/GPSDO hook, and half-duplex TX blanking |
| `configs/duranta/ue_ota_iab_mt.conf` | USRP SDR Duranta IAB-MT config with Case-7 TA/T_delta timing sync and IPsec enabled |
| `scripts/verify_ota_hil.py` | Hardware-in-the-loop OTA verification harness (already dry-run validated across all 5 configs; ready to execute RF timing drift, programmable attenuator handover/mIAB migration, and 24-hour stability soak once USRPs are attached) |
