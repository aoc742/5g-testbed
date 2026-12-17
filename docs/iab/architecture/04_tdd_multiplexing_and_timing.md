# In-Band Half-Duplex TDD Multiplexing, Guard Symbols, Pre-emptive BSR & Rel-18 mIAB Inter-Donor Architecture

**Requirements Covered:** `REQ-IAB-TDD-001`, `REQ-IAB-MIAB-001`  
**3GPP Specifications:**
- TS 38.212 §7.3.1.3.6 (DCI Format 2_5)
- TS 38.213 §14 (IAB-MT / IAB-DU H/S/NA Resource Multiplexing & Availability Indicator)
- TS 38.321 §5.4.5a, §5.27, §6.1.3.25–29 (Pre-emptive BSR, Desired/Provided Guard Symbols, Timing Adjustment `T_delta`)
- TS 38.331 v18.8.0 (`tdd-UL-DL-ConfigDedicated-IAB-MT-r16`, `IAB-ResourceConfig-r17`, `SlotFormatIndicator`, `ai-RNTI-r16`, `mobileIAB-Barred-r18`)
- TS 38.304 §5.2.3.2 (`mobileIAB-Barred` cell selection)
- TS 38.340 §5 / §6 (BAP routing & non-F1-terminating Donor-DU transit)
- TS 38.401 §6.11, §8.16, §8.17 (In-Band TDD Resource Multiplexing & Inter-Donor Rel-18 mIAB Migration)
- TS 38.423 v18.7.0 (`HandoverPreparation` mIAB IEs, `IABTransportMigrationManagement` §9.2.3.149 `IAB-TNL-Address-Request` optionality, `IABTransportMigrationModification`, `IABResourceCoordination`)
- TS 38.473 v18.8.0 (`GNBDUResourceConfiguration` Proc 33, `GNB-CU Configuration Update` Proc 4, `MIABF1SetupTriggering` Proc 90, `MIABF1SetupOutcomeNotification` Proc 91)

---

## 1. Part A — Single-Carrier Band n78 Half-Duplex TDD Multiplexing (`REQ-IAB-TDD-001`)

All RAN nodes share Band n78 (`dl_arfcn = 632628` = `3489.42 MHz`, `20 MHz` = `51 PRBs`, `30 kHz SCS`, `23.04 Msps`). To satisfy single-RF half-duplex TDD constraints on an in-band IAB-Node (`IAB-MT` RX/TX cannot overlap colocated `IAB-DU` TX/RX), the CU-CP (`configs/ocudu/cu_cp_iab_tdd.yml`) coordinates a 20-slot (10 ms) H/S/NA multiplex period:

| Slot Window (20-slot 10 ms period) | Parent `Donor-DU` | Colocated `IAB-MT-1` | Colocated `IAB-DU-1` H/S/NA | Dynamic DCI Format 2_5 (`AI-RNTI`) |
| :--- | :--- | :--- | :--- | :--- |
| **Half-Frame 0 (Slots `0..9`)** (`DDDDDDSUUU`) | Active BH DL (`0..6`) / BH UL (`7..9`) | Active BH RX (`0..6`) / BH TX (`7..9`) | **`NA`** (`dl=NA, ul=NA, flex=NA`) | Marks BH slots `NA` (`0`) |
| **Half-Frame 1 (Slots `10..19`)** (`DDDDDDSUUU`) | Idle on BH | `NA` for BH | **`H`** (`10..12`, `17..18`) + **`S`** (`13..15`, `19`) | `AI-RNTI` (`0xFFF0` / `65520`) toggles Soft slots between `S_IA` (`IA`) and `NA` |

### 1.1 Control-Plane Signaling & Colocated IPC Closed Loops

1. **CU-CP → DU Coordination:**
   - **F1AP `GNBDUResourceConfiguration` (`f1ap.procedureCode == 33`)** pushes `HSNASlotConfigList` (`HSNATransmissionPeriodicity`, `HSNADownlink`, `HSNAUplink`, `HSNAFlexible`) to `IAB-DU-1`.
   - **F1AP `GNB-CU Configuration Update` (`f1ap.procedureCode == 4`)** pushes `IAB-STC-Info` / `Cells-to-be-Barred`.
   - **RRC `RRCReconfiguration`** carries `tdd-UL-DL-ConfigDedicated-IAB-MT-r16`, `IAB-ResourceConfig-r17`, and `SlotFormatIndicator` (`ai-RNTI-r16`, `dci-PayloadSize-IAB-r16`, `sfi-CellToAddModList`) to `IAB-MT-1`.
2. **Dynamic DCI Format 2_5 → IPC Msg 4 (`IAB_IPC_MSG_TDD_HSNA_CFG`):**
   - `Donor-DU` transmits DCI Format 2_5 on Type3-PDCCH CSS scrambled by `AI-RNTI` (`65520`, MSB-first `W_k`-bit `AvailabilityCombination` indices).
   - Duranta `IAB-MT-1` MAC/PHY decodes DCI 2_5 (`nr_extract_dci_2_5()`), updates Soft slots (`S -> S_IA / NA`), and pushes 484-byte `IAB_IPC_MSG_TDD_HSNA_CFG` (`Msg 4`) to colocated `IAB-DU-1`.
3. **Guard Symbols Closed Loop (TS 38.321 §5.27, §6.1.3.28–29) & `T_delta` (IPC Msg 3):**
   - `IAB-MT-1` sends UL `Desired Guard Symbols` MAC CE (1-oct eLCID `318` / `0xFE`) to `Donor-DU`; `Donor-DU` trims switching-boundary grant symbols and replies with DL `Provided Guard Symbols` MAC CE (`318` / `0xFE`), forwarded to `IAB-DU-1` via `IAB_IPC_MSG_TIMING_SYNC` (`Msg 3`, 24B).
4. **Pre-emptive BSR Closed Loop (IPC Msg 5 → TS 38.321 §5.4.5a):**
   - `IAB-DU-1` detects child Access-UE UL BSR / scheduled PUSCH grant and sends `IAB_IPC_MSG_PRE_BSR_TRIGGER` (`Msg 5`, 8B) to `IAB-MT-1`.
   - `IAB-MT-1` packs UL `Pre-emptive BSR` MAC CE (`319` / `0xFF` or `313` / `0xF9`) to `Donor-DU`, crediting `IAB-MT-1` UL buffer status ahead of child data arrival to reduce backhaul UL latency.
5. **ZMQ RF Broker `half_duplex_audit` (`tools/zmq-rf-broker/`):**
   - Optional JSON control command `{"cmd":"half_duplex_audit","enabled":true,"pair_a":"iab_mt_1","pair_b":"iab_du_1"}` inspects `mix_block()` energy per node and counts any simultaneous TX/RX activity overlap across colocated `(IAB-MT, IAB-DU)` pairs.

---

## 2. Part B — Rel-18 Mobile IAB (`mIAB`) Inter-Donor Migration (`REQ-IAB-MIAB-001`)

`docker-compose.miab-interdonor.yml` instantiates 11 containers across two independent Donor-CU/CU-UP/Donor-DU pairs (`cu-cp-1`/`cu-up-1`/`donor-du-1` on `gnb_id=411`, `cu-cp-2`/`cu-up-2`/`donor-du-2` on `gnb_id=412`) sharing Open5GS (`10.53.1.2`) and a 5-node `zmq-rf-broker` (`10.53.1.15`).

### 2.1 Dual-Donor Anchoring & Protocol Ordering (TS 38.401 §8.16)

1. **Initial Attach & OAM Session:** `miab-mt` (`iab_allow_nas_pdu_session = 1;`) establishes `oaibap0` (`10.53.3.x`) + 1 OAM PDU session (`DRB1`) via `Donor-DU 1` / `Donor-CU 1`. Anchored `miab-du` (`PCI=20`, `mobile_iab_cell=true`) connects F1-C (`10.53.1.10`) / F1-U (`10.53.2.11`) to `Donor-CU 1` / `Donor-CU-UP 1` and serves `access-ue`.
2. **XnAP HandoverPreparation (`Proc 0`) & `PathSwitchRequest`:** Upon Event A3 (`Donor-DU 2`, `PCI=10`), `Donor-CU 1` sends XnAP `HandoverRequest` (`is_iab_node`, `is_mobile_iab_node`, OAM `DRB1`). `Donor-CU 2` allocates `non_f1_terminating_iab_donor_ue_xnap_id`, sets up `Donor-DU 2` BH-RLC + OAM `DRB1` on `cu-up-2`, and completes `PathSwitchRequest` while `Donor-CU 1` preserves `miab-du` + `access-ue` anchoring.
3. **XnAP `IABResourceCoordination` (`Proc 46`) & `IABTransportMigrationManagement` (`Proc 44`):** `Donor-CU 1` and `Donor-CU 2` exchange `boundary_node_cells_list` / `parent_node_cells_list` (PCI/PRACH collision check). `Donor-CU 2` executes **F1AP Proc 34** (`10.53.4.y` allocation) and **F1AP Proc 32** (`non_f1_terminating_topology_ind = true` BAP routes on `Donor-DU 2` toward `10.53.1.10` / `10.53.2.11`), and sends post-HO `RRCReconfiguration` (`iab-IP-AddressConfigurationList-r16` = `10.53.4.y`) to `miab-mt`.
4. **Socket Migration & Anchor Update:** `miab-mt` adds `10.53.4.y` to `oaibap0`, updates `/32` routes via `10.53.4.1`, and emits `IAB_IPC_MSG_MT_UPDATE` (`Msg 7`). `miab-du` migrates F1-U UDP (`IP_PKTINFO` `ext_bind_addr`) and F1-C SCTP (RFC 5061 ADDIP/ASCONF with `net.sctp.addip_enable=1`, `addip_noauth_enable=1`, plus controlled rebind fallback). `Donor-CU 1` executes **E1AP Proc 24** on `cu-up-1` (`10.53.3.x -> 10.53.4.y`), **F1AP `MIABF1SetupTriggering` / `OutcomeNotification` (`Proc 90/91`)**, and **XnAP `IABTransportMigrationModification` (`Proc 45`)**.

---

## 3. Verified 3GPP Protocol Conformance Details

1. **DCI Format 2_5 Band n78 SSB#0 Avoidance (`slot_offset = 1`) & TS 38.213 AI Mapping:**
   - Type3-PDCCH CSS for `AI-RNTI` uses `sl20` monitoring with `slot_offset = 1` (`*.1`) so DCI Format 2_5 CORESET#0 PDCCH candidates do not collide with Band n78 SSB#0 in slot `0`, aligned identically between OCUDU `cell_scheduler` and Duranta RRC/MAC.
   - Availability Indicator (AI) indices use the TS 38.213 Table 14-1 3-bit mapping `{0 (all NA), 7 (all S_IA), 1 (DL/Flex S_IA), 2 (UL S_IA)}` across `dci_2_5_ai_rnti_pack()` and Duranta `nr_extract_dci_2_5()`.
2. **XnAP `IABTransportMigrationManagement` `IAB-TNL-Address-Request` Optionality (TS 38.423 §9.2.3.149):**
   - When `MIAB-MT-BAP-Address` + `IAB-TNL-Addresses-To-Add` are negotiated over XnAP, `IAB-TNL-Address-Request` fields in `IABTransportMigrationManagementRequest` obey TS 38.423 §9.2.3.149 optionality rules cleanly during ASN.1 encode/decode.
3. **Controlled F1-C TNL Migration Preservation (CU-CP & `miab-du`):**
   - `Donor-CU 1` preserves `du=1` (`miab-du`), cell `PCI=20`, and connected `access-ue` contexts across `awaiting_tnl_migration` with a swappable buffering `f1ap_tx_pdu_notifier` while `miab-du` performs `trigger_controlled_rebind()` (`disconnect_from_cu_cp()` with `SO_LINGER {1, 0}` immediate close + `f1c_disconnection_handling_procedure` reconnect from `10.53.4.y`).
