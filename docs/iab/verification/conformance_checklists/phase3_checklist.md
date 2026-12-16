# Phase 3 Human Conformance & Exit-Gate Checklist

**Branch Alignment:**
- Workspace root: `feat/iab-workspace`
- `src/ocudu`: `feat/iab-rel18`
- `src/openairinterface5g`: `feat/iab-mt-rel18`

## Exit-Gate Criteria

- [x] **TS 38.413 §8.2 / §8.3 / §8.7 NGAP IAB/mIAB Indication & Strict Authorization (`REQ-IAB-NGAP-001`):**
  - `NGSetupResponse` parses `IAB-Supported` (200) and `Mobile-IAB-Supported` (404) into `ngap_context_t`.
  - `InitialUEMessage` encodes `IAB-Node-Indication` (201) and `Mobile-IAB-Node-Indication` (402).
  - Default `cu_cp.iab.iab_allow_unauth_open5gs: false` rejects unauthorized IAB/mIAB-MTs (`IAB-not-authorized` / `Mobile-IAB-not-authorized`) before `InitialUEMessage` and on `InitialContextSetupRequest`; explicit `not_authorized` is always rejected even when `iab_allow_unauth_open5gs: true`.
  - 40s `request_pdu_session_timer` is disarmed for authorized IAB/mIAB-MTs lacking `PDUSessionResourceSetupListCxtReq`.
- [x] **TS 38.304 §5.2.3.2 & TS 38.331 SIB1 IAB/mIAB Cell Selection & Barring (`REQ-IAB-RRC-001`):**
  - OCUDU DU (`asn1_sys_info_packer.cpp`, `du_cell_manager`) encodes `iab-Support-r16` and `mobileIAB-Support-r18` per PLMN entry and omits them dynamically upon `iab_barred` / `mobile_iab_barred` F1AP `GNB-CU Configuration Update`.
  - Duranta `--iab-mt` / `--miab-mt` (`nr_rrc_process_sib1_iab`) inspects the selected PLMN entry across `plmn-IdentityInfoList` and aborts camping cleanly (ASan-free) when `iab-Support-r16` / `mobileIAB-Support-r18` is absent.
- [x] **TS 38.331 §5.3.3.4 / §5.3.5 / §5.7.11 / §6.2 RRC IAB/mIAB Signaling & L2 Wiring (`REQ-IAB-RRC-002`):**
  - Duranta encodes `RRCSetupComplete` (`v1610->iab-NodeIndication-r16` / `v1800->mobileIAB-NodeIndication-r18`), Rel-18 IAB/mIAB `UECapabilityInformation`, and `IABOtherInformation-r16`.
  - OCUDU CU-CP (`iab_stage1_config_routine`) runs idempotent Stage-1 setup and sends `RRCReconfiguration` carrying `bap-Config-r16`, `iab-IP-AddressConfigurationList-r16`, and DU-owned `masterCellGroup` (`ext2`: `bap-Address-r16`, `bh-RLC-ChannelToAddModList-r16` with `eLCID >= 320`).
  - Duranta wires `nr_bap_entity_init`, `nr_bap_tun_create("oaibap0")`, `nr_rlc_add_bh_rlc_channel`, and MAC-thread `nr_mac_register_bh_lc` cleanly under ASan.
- [x] **TS 38.473 §8.3 / §8.14–§8.17 F1AP IAB/mIAB Procedures (`REQ-IAB-F1AP-001`):**
  - CU-CP and DU implement `BAPMappingConfiguration` (proc 32), `IABTNLAddressAllocation` (proc 34 with Stage-1 DU pool allocator), `IABUPConfigurationUpdate` (proc 35), `MIABF1SetupTriggering` (proc 90), `MIABF1SetupOutcomeNotification` (proc 91), `Cells-to-be-Barred` IAB/mIAB barring, and UE Context BH-RLC setup/mod/release.
- [x] **TS 38.463 §8.2.9 / §8.2.10 / §9.3 E1AP IAB & CU-UP QoS Marking (`REQ-IAB-E1AP-001`):**
  - CU-CP and CU-UP implement `IAB-UPTNLAddressUpdate` (proc 24) and `IABPSKNotification` (proc 28), parse `qos_map_info` (`dscp`, `flow_label`), and `udp_network_gateway_impl` attaches per-packet `IP_TOS` / `IPV6_TCLASS` cmsg and 20-bit `sin6_flowinfo` Flow Label.
- [x] **TS 23.501 §5.34 NAS Registration & OAM vs F1 TNL IP Separation (`REQ-IAB-NAS-001`):**
  - Duranta `--iab-mt` completes 5GS Registration without emitting `PDU Session Establishment Request` or opening `oaitun_ue1`, while binding F1 TNL IPv4 (`10.53.3.x`) solely on `oaibap0`.
- [x] **Unit & ASan Test Gate:** `make test-ocudu` and `make test-duranta` pass 100% (including `ngap_test`, `rrc_ue_test`, `f1ap_cu_test`, `f1ap_du_test`, `f1ap_asn1_packer_test`, `e1ap_cu_cp_test`, `e1ap_cu_up_test`, `e1ap_asn1_packer_test`, `cu_up_test`, `cu_cp_iab_auth_test`, `cu_cp_iab_f1_e1_test`, `du_ue_config_test`, `du_manager_procedure_test`, `du_processor_test`, `ue_manager_test`, `sib_test`, `udp_network_gateway_test`, and ASan `nr_rrc_iab_test` / `test_asn1_msg` / `test_nr_bap`).
- [x] **Stage-1 Live ZMQ & PCAP Gate (`make verify-phase3`):**
  - Strict default (`iab_allow_unauth_open5gs: false`) rejects IAB-MT against unmodified Open5GS.
  - Lab-compat Stage-1 run attaches Duranta `--iab-mt`, creates `oaibap0` (`10.53.3.x`), creates zero `oaitun_ue1`, tears down with zero leftover processes, and passes `verify_iab_pcap.py --profile phase3-stage1 --allow-lab-open5gs`.
- [x] **Zero-Regression Legacy Access UE Gate (`make e2e-baseline`):** Standard Access UE (without `--iab-mt`) attaches, creates `oaitun_ue1`, pings `10.45.0.1` (`0%` loss), and passes `verify_iab_pcap.py --profile phase0-baseline`.
- [x] **Traceability Gate (`make verify-traceability`):** `docs/iab/requirements.yaml`, `spec_traceability_matrix.md`, `test_plan_matrix.md`, `verify_iab_pcap.py --self-test`, and golden vector checks exit `0`.

## Sign-Off Evidence

- **Gate 1 (`GATE_RESULT.md`: PASS) & Gate 2 (Reviewers & Challenger: PASS):**
  - `make verify-traceability`: PASS (`docs/iab/requirements.yaml`, `verify_iab_pcap.py --self-test`, BAP & MAC golden vectors).
  - `make test-all`:
    - `test-broker`: **7/7** tests passed.
    - `test-ocudu`: **1278/1278** `ctest` cases passed + **333** `mac_test` + **246** `scheduler_test` + **5** `du_bearer_test`.
    - `test-duranta`: **8/8** ASan test suites passed (zero ASan errors/leaks).
  - `make verify-phase3`: PASS — strict default (`iab_allow_unauth_open5gs: false`) rejected unauthorized IAB-MT; lab-compat Stage-1 run created `oaibap0` (`10.53.3.10/24` + `10.53.3.11/24`), suppressed `oaitun_ue1`, tore down with zero leftover processes, and passed `verify_iab_pcap.py --profile phase3-stage1 --allow-lab-open5gs`.
  - `make e2e-baseline`: PASS — legacy Access UE attached over `oaitun_ue1`, passed **5/5** ICMP pings to `10.45.0.1` (`0%` packet loss), and passed `phase0-baseline` PCAP verification.
