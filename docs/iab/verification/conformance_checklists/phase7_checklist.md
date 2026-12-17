# Phase 7 Human Conformance & Exit-Gate Checklist

**Branch Alignment:**
- Workspace root: `feat/iab-workspace`
- `src/ocudu`: `feat/iab-rel18`
- `src/openairinterface5g`: `feat/iab-mt-rel18`

## Exit-Gate Criteria

- [x] **ZMQ RF Broker Optional Half-Duplex Audit (`tools/zmq-rf-broker/`):**
  - `channel_matrix` supports `{"cmd":"half_duplex_audit"}` with per-node `tx_active_blocks`, `rx_active_blocks`, `tx_rx_overlap_blocks`, and colocated pair collision counters (`collision_blocks`, `a_tx_b_tx_blocks`, `a_tx_b_rx_blocks`, `a_rx_b_tx_blocks`, `a_rx_b_rx_blocks`).
  - `make test-broker` passes `8/8` (`ChannelMatrixTest.HalfDuplexAuditTracksTddIsolationAndCollisions` + existing 7 tests).
- [x] **Part A & Part B Workspace Configs, Compose & Runners:**
  - Part A configs: `configs/ocudu/cu_cp_iab_tdd.yml` (`iab_allow_unauth_open5gs: false` default, `tdd_hsna_enabled: true`, `ai_rnti: 65520`, `hsna_period_slots: 20`), `configs/ocudu/du_zmq_iab_donor_tdd.yml`, `configs/ocudu/du_zmq_iab_hop1_tdd.yml`, `configs/duranta/ue_iab_mt_tdd_zmq.conf` (`C = 3489420000L;`).
  - Part B Compose & configs: `docker-compose.miab-interdonor.yml` (11 containers including `cu-up-2`, zero `SYS_NICE`, `net.sctp.addip_enable=1` + `net.sctp.addip_noauth_enable=1` on `cu-cp-1` and `miab-mt`), `configs/broker/miab_interdonor_2donor_1miab_1ue.conf`, `configs/ocudu/cu_cp_miab_donor1.yml` (10 external cell fields), `configs/ocudu/cu_cp_miab_donor2.yml`, `configs/ocudu/cu_up_miab_donor2.yml`, `configs/ocudu/du_zmq_miab_donor1.yml`, `configs/ocudu/du_zmq_miab_donor2.yml`, `configs/ocudu/du_zmq_miab_du.yml`, `configs/duranta/ue_miab_mt_zmq.conf` (`iab_allow_nas_pdu_session = 1;`, `C = 3489420000L;`), `configs/duranta/ue_access_miab_zmq.conf`.
  - Runners & PCAP checks: `scripts/run_phase7_tdd.py`, `scripts/run_phase7_miab_interdonor.py`, and `scripts/verify_iab_pcap.py` (`phase7-tdd` & `phase7-miab-interdonor` profiles + `allow_lab_open5gs` support, `--self-test` OK).
- [x] **OCUDU & Duranta Phase 7 Unit Test Gates (`M7-1` / `M7-2`):**
  - OCUDU CTest (`dci_packing_test`, `scheduler_test` / `scheduler_iab_tdd_hsna_test`, `mac_test` / `iab_mac_elcid_ce_test`, `xnap_test` / `xnap_iab_migration_test`, `cu_cp_test` / `cu_cp_iab_miab_migration_test`, `du_iab_manager_test`, `du_iab_ipc_test`, `du_cell_manager_test`, `du_bearer_test`, `du_high_cu_iab_routing_test`).
  - Duranta ASan CTest (`test_nr_ue_dci_2_5`, `nr_rrc_iab_test`, `test_nr_bap`, `test_nr_bap_ipc`, `test_nr_mac_iab_ce`).
- [x] **Part A Live E2E: In-Band Half-Duplex TDD (`REQ-IAB-TDD-001` via `make phase7-tdd`):**
  - Single-carrier Band n78 (`3489.42 MHz`) 1-hop E2E with F1AP Proc 33 & Proc 4, RRC `SlotFormatIndicator` / `IAB-ResourceConfig-r17`, DCI Format 2_5 `S -> S_IA/NA` (`slot_offset = 2` Band n78 SSB#0 avoidance + TS 38.213 3-bit AI mapping `{0,7,1,2}`), `du_hop1` CSI-RS aligned to Hard DL slots `[10, 11, 12]`, Desired/Provided Guard Symbols MAC CEs, Pre-emptive BSR IPC + UL MAC CE (`baseline=422.11 ms -> pre_bsr=359.97 ms`, `delta=+62.14 ms`), ZMQ broker `half_duplex_audit` TX telemetry (`audited_blocks=35161, iab_mt_1.tx_active=6550, iab_du_1.tx_active=3648`; OTA SFN0 clock alignment is Phase 9 `REQ-IAB-OTA-001`) paired with strict `du_hop1.log` `Slot decisions pci=2` NA-slot (`[0..9, 16]`) compliance assertion (`0` NA-slot violations across `1030` Hard/Soft-IA grants, `230` in Soft slots `[13,14,15,19]`), Access-UE-1 `ping` (`8/8`, `0%` loss) + `iperf3` (`TCP 1.14 Mbps`, `UDP 1.39 Mbps`), and `phase7-tdd` `tshark` PCAP verification (`7/7` PASS).
- [x] **Part B Live E2E: Rel-18 mIAB Inter-Donor XnAP Migration (`REQ-IAB-MIAB-001` via `make phase7-miab`):**
  - 11-container Dual-Donor stack (memory-tuned OCUDU `buffer_pool` / `max_nof_ues`), XnSetup + mIAB HandoverPreparation + PathSwitchRequest (OAM `DRB1` -> `cu-up-2`), `IABResourceCoordination` + `IABTransportMigrationManagement` (TS 38.423 §9.2.3.149 `IAB-TNL-Address-Request` optionality) + F1AP Proc 34/32 on `Donor-DU 2` + post-HO `RRCReconfiguration` (`10.53.4.10`) + `MT_UPDATE` + `miab-du` F1-U/F1-C controlled TNL migration preservation (CU-CP `awaiting_tnl_migration` + DU `disconnect_from_cu_cp()` + `SO_LINGER {1,0}` immediate rebind) + E1AP Proc 24 on `cu-up-1` + `MIABF1SetupTrigger`/`OutcomeNotification` + `IABTransportMigrationModification`, Access-UE `ping` (`5/5`, `0%` loss, avg RTT `364.76 ms`) + `iperf3` (`TCP 0.78 Mbps`, `UDP 1.82 Mbps`) after `donor_du_1` link cut, and `phase7-miab-interdonor` `tshark` PCAP verification (`16/16` PASS).
- [x] **Zero-Regression Gates (`verify-phase6`) & Traceability Sign-Off:**
  - `make verify-phase6` passed cleanly (OCUDU + Duranta unit tests, 2-hop Stages 1, 2a/2b migration, Stage 3 BH RLF cut + sub-T311 recovery `5/5` `0%` loss, and `18/18` PCAP assertions PASS).
  - `REQ-IAB-TDD-001` and `REQ-IAB-MIAB-001` promoted to `VERIFIED` in `docs/iab/requirements.yaml` with `make sync-traceability` & `make verify-traceability` (`31` requirements validated, `37` unique PCAP display filters validated against `tshark`, `7` PCAP profiles) green.

## Current Status

- **Status:** `VERIFIED` (Part A `phase7-tdd`, Part B `phase7-miab`, `verify-phase6` regression gate, `verify-pcap`, `test-broker` `8/8`, and `verify-traceability` all passed).
