# Phase 6 Human Conformance & Exit-Gate Checklist

**Branch Alignment:**
- Workspace root: `feat/iab-workspace`
- `src/ocudu`: `feat/iab-rel18`
- `src/openairinterface5g`: `feat/iab-mt-rel18`

## Exit-Gate Criteria

- [x] **2-Hop Workspace Topology & RF Isolation (`REQ-IAB-MHOP-001`):**
  - `docker-compose.iab-2hop.yml` defines 10 containers (`open5gs`, `ocudu-cu-cp`, `ocudu-cu-up`, `ocudu-du`, `zmq-rf-broker`, `iab-mt-1`, `iab-du-1`, `iab-mt-2`, `iab-du-2`, `access-ue-2`) with shared `network_mode`/`ipc` and separate `iab1-ipc` (`/run/iab-ipc`) and `iab2-ipc` (`/run/iab-ipc2`) UDS/SHM volumes.
  - `configs/broker/iab_2hop_1donor_2iab_1ue.conf` configures 6 ZMQ RF nodes with ONLY `donor_du <-> iab_mt_1`, `iab_du_1 <-> iab_mt_2`, and `iab_du_2 <-> access_ue_2` active initially (`donor_du <-> iab_mt_2`, `donor_du <-> access_ue_2`, and `iab_du_1 <-> access_ue_2` muted >= 120 dB).
  - `configs/ocudu/cu_cp_iab_2hop.yml` enforces `iab_allow_unauth_open5gs: false` by default, enables `trigger_handover_from_measurements: true` + Event A3 `report_configs`, and uses internal-only `cu_cp.mobility.cells` (`0x66c000`, `0x66c002`, `0x66c003`).
  - `configs/ocudu/du_zmq_iab_hop1_2hop.yml` (`gnb_du_id: 1`, `pci: 2`, `sector_id: 2`, `iab_support: true`), `configs/ocudu/du_zmq_iab_hop2.yml` (`gnb_du_id: 2`, `pci: 3`, `sector_id: 3`, `iab_support: false`, `/run/iab-ipc2/iab_ctrl.sock`), `configs/duranta/ue_iab_mt2_zmq.conf` (`IMSI=001010123456781`, `C = 3489420000L;`), and `configs/duranta/ue_access_iab_hop2_zmq.conf` (`IMSI=001010123456782`, `C = 3489420000L;`).
- [x] **Unit Test Gates (`make verify-phase6`):**
  - OCUDU CTest: `576/576` passed (`bap_test`, `du_iab_ipc_test`, `du_iab_manager_test`, `du_iab_bap_test`, `ue_manager_test`, `du_ue_config_test`, `du_manager_procedure_test`, `cu_cp_iab_routing_test`, `cu_cp_iab_f1_e1_test`, `cu_cp_test`), plus `mac_test` (`333/333`), `scheduler_test` (`247/247`), and `du_bearer_test` (`5/5`).
  - Duranta ASan CTest: `5/5` passed (`test_nr_bh_rlc_bap`, `test_nr_bap`, `test_nr_bap_ipc`, `test_nr_mac_iab_ce`, `nr_rrc_iab_test`).
- [x] **Stage 1: 2-Hop Attachment & Data Plane (`REQ-IAB-MHOP-001`):**
  - `iab-mt-1` (`oaibap0=10.53.3.10`, `PCI=1`), `iab-mt-2` (`oaibap0=10.53.3.12`, `parent=0x002`, `PCI=2`), `access-ue-2` (`oaitun_ue1=10.45.0.2`, `PCI=3`) attached over RF-isolated 2-hop chain (`6` broker nodes, ONLY `3` 2-hop links unmuted).
  - 2-hop ICMP ping (`10.45.0.2 <-> 10.45.0.1`): `5/5` packets, `0%` loss (`min/avg/max = 364.907/479.450/597.241 ms`).
  - `iperf3` TCP (`-t 8`): `0.96 Mbps` (`> 0.3 Mbps`); `iperf3` UDP (`-b 2M -t 5`): `1.85 Mbps` (`> 0.3 Mbps`).
- [x] **Stage 2: Dynamic Parent Migration via Broker Attenuation Sweep (`REQ-IAB-MIG-001`):**
  - Forward sweep (`IAB-DU-1 -> Donor-DU`): Event A3 MeasurementReport + intra-CU HO to `Donor-DU (PCI=1)`, `oaibap0=10.53.3.12` & `iab-du-2` F1-C SCTP preserved; Stage 2a ICMP ping `5/5`, `0%` loss (`210.239/272.141/337.078 ms`).
  - Reverse sweep (`Donor-DU -> IAB-DU-1`): Event A3 + intra-CU HO back to `IAB-DU-1 (PCI=2)`, `iab-du-2` F1-C SCTP preserved; Stage 2b ICMP ping `5/5`, `0%` loss (`625.056/646.689/662.128 ms`).
- [x] **Stage 3: Live BH RLF Cut, Downstream Propagation & Sub-T311 Recovery (`REQ-IAB-RLF-001`):**
  - Live `cut_link("donor_du", "iab_mt_1")`: `iab-mt-1` detected BH RLF (`T310`), emitted `IAB_IPC_MSG_BH_RLF_EVENT`, and `iab-du-1` propagated `BH_RLF_INDICATION` downstream to `iab-mt-2`.
  - Sub-T311 link restoration (`donor_du <-> iab_mt_1 @ 0.0 dB`): `iab-mt-1` & `iab-mt-2` completed RRC Reestablishment + `BH_RLF_RECOVERY_INDICATION` / `BH_RLF_NORMAL`, F1-C SCTP recovered on `iab-du-1` and `iab-du-2`, and Stage 3 ICMP ping passed `5/5`, `0%` loss (`247.642/329.350/394.207 ms`).
- [x] **PCAP Profile & Traceability Verification (`phase6-2hop [lab-open5gs]`, 18/18 PASS):**
  - `cu_cp_ngap.pcap`: `2` NGSetup (`procedureCode == 21`), `3` InitialUEMessage (`procedureCode == 15`), `2` IAB-Node-Indication, `2` PDUSessionResourceSetup (`procedureCode == 29`).
  - `cu_cp_e1ap.pcap`: `2` E1Setup (`procedureCode == 3`), `8` E1AP IAB UP TNL Address Update (`procedureCode == 24`).
  - `cu_cp_f1ap.pcap`: `6` F1Setup (`procedureCode == 1`), `27` BAPMappingConfiguration (`procedureCode == 32`), `2` UEContextSetupRequest w/ BH-RLC (`procedureCode == 5`), `2` ULRRCMessageTransfer Event A3 MeasurementReport (`procedureCode == 13`), `2` UEContextSetupResponse DUtoCURRCContainer w/ `reconfigurationWithSync` (`procedureCode == 5`), `2` UEContextModificationRequest w/ `RRCContainer` (`procedureCode == 7`), `2` InitialULRRCMessageTransfer w/ `rrcReestablishmentRequest` (`procedureCode == 11`).
  - Hop PCAPs: `du_hop1_2hop_f1ap.pcap` (`2` F1Setup w/ BAPAddress), `du_hop2_f1ap.pcap` (`2` F1Setup w/ BAPAddress), `du_hop2_f1u.pcap` (`2677` GTP-U), `du_hop1_2hop_mac.pcap` (`2637` MAC eLCID 33), `du_hop2_mac.pcap` (`1514` MAC).

## Current Status

- **Status:** `VERIFIED` (`REQ-IAB-MHOP-001`, `REQ-IAB-MIG-001`, `REQ-IAB-RLF-001` verified via `make verify-phase6`; all unit tests, live 2-hop Stages 1–3, and 18/18 `phase6-2hop` PCAP assertions passed).
