# Phase 8 Human Conformance & Exit-Gate Checklist

**Branch Alignment:**
- Workspace root: `feat/iab-workspace`
- `src/ocudu`: `feat/iab-rel18`
- `src/openairinterface5g`: `feat/iab-mt-rel18`

## Exit-Gate Criteria

- [x] **ZMQ Virtual RF Broker Extensions (`tools/zmq-rf-broker/`):**
  - 6-node NR-DC matrix (`donor_du_1`, `donor_du_2`, `iab_mt_1_mcg`, `iab_mt_1_scg`, `iab_du_1`, `access_ue_1`) with independent per-link attenuation, delay, next-block deterministic `cut_link` timing + wall-clock log, and generalized `half_duplex_audit` across arbitrary node pairs/triplets (`nodes` / `pair_c` / `group`).
  - `make test-broker` passes `10/10` (`ChannelMatrixTest.DualParentNrdcTripletHalfDuplexAuditAndCutLinkNextBlockTiming`, `ZmqRfBrokerIntegrationTest.NrdcSixNodeDualParentIsolationAndSubTickCutLink`, and existing 8 tests).
- [x] **Lean 10-Container Compose, Configs, Runner & PCAP Profile (`M8-3`):**
  - `docker-compose.iab-nrdc.yml` (10 containers omitting `cu-up-2`, zero `CAP_SYS_NICE`, SCTP ADDIP sysctls on `cu-cp-1` & `iab-mt-1`).
  - `configs/broker/iab_nrdc_2donor_1iab_1ue.conf`, `configs/ocudu/{cu_cp_nrdc_mn,cu_up_nrdc_mn,du_zmq_nrdc_mcg,cu_cp_nrdc_sn,du_zmq_nrdc_scg,du_zmq_nrdc_iab}.yml` (`buffer_pool.nof_segments: 32768/65536`, `max_nof_ues: 64`, `iab_allow_unauth_open5gs: false`, `ipsec_enabled: false` default, `inter_du_bap_port: 38474`), and `configs/duranta/{ue_nrdc_iab_mt_zmq,ue_nrdc_access_zmq}.conf` (`C = 3489420000L;`).
  - `scripts/run_phase8_nrdc.py` (Stages A, B1, B2, C, D), `scripts/verify_iab_pcap.py` (`PROFILES["phase8-nrdc"]` + `--self-test` + `--validate-filters`), `Makefile` (`phase8-nrdc`, `verify-phase8`, `down-nrdc`), `docs/iab/architecture/06_nrdc_dual_parent_design.md`.
- [x] **OCUDU MN/SN XnAP, RRC, F1-C/F1-U, Inter-DU BAP & Unit Gates (`M8-1`):**
  - `make test-ocudu` (`verify-phase8` Phase 8 regex across 13 targets): **`104/104`** passed (`xnap_test`, `cu_cp_iab_nrdc_test`, `cu_cp_iab_routing_test`, `cu_cp_iab_f1_e1_test`, `du_high_cu_iab_routing_test`, `du_iab_manager_test`, `du_iab_ipc_test`, `du_iab_bap_test`, `bap_test`, `bap_rt_determinism_test`, `iab_ipsec_xfrm_test`, `du_high_config_validator_test`, `cu_cp_unit_config_validator_test`).
- [x] **Duranta Dual-CG PHY/MAC/RLC/RRC/BAP/IPsec Unit Gates (`M8-2`):**
  - `make test-duranta` (`verify-phase8` Phase 8 ASan regex): **`6/6`** test suites passed (`nr_rrc_iab_test`, `test_nr_bap`, `test_nr_bap_ipc` with `sizeof(iab_ipc_scg_status_t) == 16`, `test_nr_bap_rt` with `alloc_count == 0` / `p99 < 200 µs`, `test_nr_bap_ipsec`, `test_nr_mac_iab_ce`).
- [x] **Live 10-Container NR-DC E2E (`make phase8-nrdc` & `make verify-phase8`):**
  - Stage A: Concurrent mixed-DSCP throughput (`MCG(DSCP=0)=0.72 Mbps`, `SCG(DSCP=46)=0.72 Mbps`) + `Access-UE-1` `5/5` ICMP ping (`0%` loss).
  - Stage B1 (SCG cut): `sent=200 recv=200`, `nr_gap_ms=0.00 ms < 50 ms`, post-cut ping `5/5` (`0%` loss), `SCGFailureInformation` + XnAP `ScgFailureTransfer` (Proc 42) + zero `IAB_IPC_BH_RLF_DETECTED`.
  - Stage B2 (MCG cut): `sent=200 recv=190`, `nr_gap_ms=25.73 ms < 50 ms` (`slowdown=7.77x`), post-cut ping `10/10` (`0%` loss), `iperf3 TCP=0.97 Mbps`, `UDP=1.42 Mbps`, `MCGFailureInformation-r16` over SCG SRB3 + XnAP Proc 15 `RRCTransfer`, `20 ms` fast BH-RLF, zero `IAB_IPC_BH_RLF_DETECTED`, zero `RRCReestablishment`.
  - Stage C: Dual-CG Phase 9 compatibility (`ipsec_enabled: true` + E1AP Proc 28 + dual-CG `ip xfrm` active on `cu-cp-1`/`cu-up-1`/`iab-mt-1`, ESP counters `+5`/`+78`/`+85` pkts, `10/10` post-cut ping `0%` loss, `delay_samples=24` `T_delta err_sfn0=0.130 µs < 1.5 µs`, BAP `p99=50.0 µs < 200 µs`, `late_tx=0`).
  - Stage D: `scripts/verify_iab_pcap.py --profile phase8-nrdc --allow-lab-open5gs` passes **`20/20`** assertions (`xnap.procedureCode==7/8/15/42`, `f1ap.procedureCode==1/12/13/32/34`, `e1ap.procedureCode==24/28`, `gtp=7929`, `esp=53/77`, `mac-nr.lcid==33` on both `donor_du_1=4922` & `donor_du_2=5463`).
- [x] **Traceability Sign-Off:**
  - `REQ-IAB-NRDC-001` promoted to `VERIFIED` in `docs/iab/requirements.yaml`; `make sync-traceability` & `make verify-traceability` (`31/31` requirements, `9` PCAP profiles, `46` display filters) passed; `make verify-phase8` exit `0`.

## Current Status

- **Status:** `VERIFIED` (`make verify-phase8` exit `0`: `test-broker` `10/10`, `test-ocudu` `104/104`, `test-duranta` `6/6`, live 10-container `make phase8-nrdc` Stages A/B1/B2/C/D `20/20` PCAPs PASS, `verify-traceability` `31/31` PASS, `verify-pcap --validate-filters` `46/46` PASS).
