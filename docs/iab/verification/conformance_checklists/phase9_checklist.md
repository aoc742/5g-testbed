# Phase 9 Human Conformance & Exit-Gate Checklist

**Branch Alignment:**
- Workspace root: `feat/iab-workspace`
- `src/ocudu`: `feat/iab-rel18`
- `src/openairinterface5g`: `feat/iab-mt-rel18`

## Exit-Gate Criteria

- [ ] **OTA Timing Alignment (`REQ-IAB-OTA-001` — TS 38.213 §4.2, TS 38.321 §6.1.3.21/25/38):**
  - `docs/iab/test_vectors/mac_elcid_ces.json` & `scripts/verify_mac_vectors.py` include `DL_ELCID_CASE7_TA_OFFSET = 242` (`kind = "case7_ta_offset"`), passing `--self-test` and `--check` across OCUDU & Duranta.
  - Parent DU `ta_management_system` measures UL `n_ta_diff` for `is_iab_mt` UEs and emits `TIMING_DELTA` (`eLCID=255`) / `CASE7_TA_OFFSET` (`eLCID=242`).
  - Duranta IAB-MT computes $\Delta T_{\text{DU-TX}} = \lfloor T_{\text{TA}}/2 \rfloor + T_\Delta$ (`+ T_offset_2` in Case 7) and emits 24B `IAB_IPC_MSG_TIMING_SYNC`.
  - Colocated OCUDU IAB-DU disciplines single-point `lower_phy_baseband_processor::sfn0_fine_offset_samples` via `iab_ru_timing_sync_adapter` with wrap-safe hyper-frame arithmetic and monotonic forward slot guard, converging `< ±1.5 µs` under ZMQ `delay_samples` skew.
- [ ] **Real-Time Hardening, Zero-Alloc Audit & OTA Readiness (`REQ-IAB-RF-001` — TS 38.174 §6/§7):**
  - Lock-free MPSC `du_iab_ipc_client::push_du_to_mt()`, stack-allocated `du_bap_tun_bridge::on_new_sdu()`, double-buffered lock-free/zero-alloc `bap_entity` & `nr_bap_entity` hot paths.
  - OCUDU `bap_rt_determinism_test` and Duranta ASan `test_nr_bap_rt` assert `alloc_count == 0` over 10,000 PDUs and `p99 < 200 µs`.
  - Graceful `EPERM` fallback for `SCHED_FIFO` / CPU pinning (zero `SYS_NICE` in `docker-compose.iab-phase9.yml`).
  - `lower_phy` `late_tx_deadlines` telemetry, `rf_frontend_blanking_controller` / `nr_ue_rf_blanking.h`, `clock_sources::source::PTP`, USRP OTA HIL configs, `docs/iab/guides/ota_deployment.md`, and `scripts/verify_ota_hil.py --dry-run`.
- [ ] **TS 33.501 §16 NDS/IP IPsec Protection (`REQ-IAB-SEC-001` — TS 33.501 §16, TS 38.463 Proc 28):**
  - `ipsec_enabled: false` default for legacy ZMQ debug (`verify-phase7` regression-free), `ipsec_enabled: true` in `cu_cp_iab_sec.yml`, `cu_up_iab_sec.yml`, `ue_iab_mt_sec_zmq.conf`, and OTA HIL configs (`iab_allow_unauth_open5gs: false`).
  - CU-CP installs F1-C `NETLINK_XFRM` ESP SAs/SPDs and dispatches E1AP Proc 28 `IABPSKNotification` inside `iab_integration_routine` / `iab_stage1_config_routine` / `iab_miab_migration_routine` before `RRCReconfiguration`; CU-UP installs F1-U SAs/SPDs rejecting loopback addresses; Duranta IAB-MT installs matching `rfc4106(gcm(aes))` SAs/SPDs before `MT_READY`.
  - Live `make phase9-ota-sec` passes Stage A (E1AP Proc 28, active `ip xfrm`, ESP PCAP, `ping` + `iperf3`) & Stage B (ZMQ `delay_samples` skew `< ±1.5 µs`, `late_tx_deadlines == 0`, BAP `p99 < 200 µs`) and `scripts/verify_iab_pcap.py --profile phase9-ota-sec --allow-lab-open5gs`.
- [ ] **Zero-Regression & Traceability Gates:**
  - `make verify-traceability`, `make verify-pcap` (`--validate-filters`), `make verify-phase9`, `make verify-phase7`, `make verify-phase6`, `make verify-phase5`, and `make e2e-baseline` all pass.

## Current Status

- **Status:** `IN_PROGRESS` (Workspace compose, ZMQ-sec & OTA HIL configs, MAC Case-7 vectors, runners, PCAP profile, and documentation implemented; awaiting M9-1/M9-2 build/unit confirmation and live `make verify-phase9` execution).
