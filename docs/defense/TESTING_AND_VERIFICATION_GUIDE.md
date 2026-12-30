# Defense-Ready OCUDU — Testing & Verification Guide

This guide provides exact, reproducible procedures to build, test, and verify every defense feature implemented in OCUDU (`src/ocudu` on branch `feat/defense-ready`) inside this 5G development workspace (`Intel Aether 5GC` + `OCUDU CU-CP/CU-UP/DU` + `ZMQ RF Broker` + `Duranta 5G NR UE`).

---

## 1. Prerequisites & Environment Check

Verify the workspace containers are healthy, WSL2 SCTP is enabled, and `src/ocudu` is on `feat/defense-ready`:

```bash
make ps
make check-sctp
git -C src/ocudu status -sb
# Expected: ## feat/defense-ready...origin/feat/defense-ready
```

If `ocucp`, `ocuup`, or `odu` have not yet been built on `feat/defense-ready`, compile them incrementally (Ninja + `ccache`):

```bash
make build-ocudu
```

---

## 2. One-Command Verification Targets (Workspace `Makefile`)

| Command | What It Verifies | Expected Result |
| :--- | :--- | :--- |
| `make verify-defense-traceability` | Runs `src/ocudu/scripts/verify_defense_traceability.py --check` | `23 defense requirements, 85 source file links, 83 GoogleTest case links, 3 reference configs verified (all LF-clean)` |
| `make test-defense` | Builds & executes all 12 defense GoogleTest binaries + 2 config-validator binaries inside `ocudu-cu-cp` | `14/14` test binaries PASS (0 failures) |
| `make verify-defense-configs` | Runs live `--dryrun` schema & constraint validation against real `ocucp` and `odu` binaries on all 3 turnkey YAML configs | `3/3` configs PASS (exit code 0) |
| `make verify-defense-fast` | Runs traceability + `test-defense` + `verify-defense-configs` (no live RF attach) | All checks PASS in ~10 s (when cached) |
| `make verify-defense` | Runs `verify-defense-fast` + `make e2e-baseline` + live `cu_cp.log` key-redaction audit | Full software + live 5G SA E2E PASS (0% packet loss, `[REDACTED]` keys confirmed) |

---

## 3. Feature-by-Feature Verification Procedures

### Workstream 1 — Crypto Compliance, Zeroization, OFH MACsec & CSfC (`DEF-SEC-001` .. `DEF-SEC-004`)

**What to verify:**
- `DEF-SEC-001`: `fips_140_3` and `cnsa_2_0` profiles allow only AES (`NEA2`/`NIA2`), strictly reject `NEA0`/`NIA0`, `NEA1`/`NIA1` (SNOW 3G), and `NEA3`/`NIA3` (ZUC) across attach, handover, and Xn context retrieval, and mandate UP integrity/confidentiality.
- `DEF-SEC-002`: Deterministic `mbedtls_platform_zeroize` wipes all key structs & engines; raw AS keys are never printed in logs; `emergency_zeroize` command requires `{"confirm": true}` and wipes registered key stores.
- `DEF-SEC-003`: Split 7.2x OFH L2 MACsec AES-256-GCM encrypts/decrypts frames with +32B overhead, rejects tampered frames without advancing the replay window, enforces sliding-window anti-replay, and supports live key rotation.
- `DEF-SEC-004`: DTLS 1.2+/CNSA cipher & curve policy validation, UDP CSfC MTU clamping + DSCP (`IP_TOS`/`IPV6_TCLASS`) preservation, and AES-256-GCM (288-bit) NETLINK_XFRM IPsec.

**Automated Unit Test Commands:**
```bash
docker exec ocudu-cu-cp bash -lc "
  cmake --build /workspace/ocudu-build --target \
    defense_crypto_policy_test macsec_protector_test defense_transport_security_test \
    security_test ciphering_engine_test integrity_engine_test iab_ipsec_xfrm_test \
    udp_network_gateway_test vlan_ethernet_frame_builder_test cu_cp_unit_config_validator_test -- -j4 &&
  /workspace/ocudu-build/tests/unittests/security/defense_crypto_policy_test --gtest_brief=1 &&
  /workspace/ocudu-build/tests/unittests/ofh/ethernet/macsec_protector_test --gtest_brief=1 &&
  /workspace/ocudu-build/tests/unittests/gateways/defense_transport_security_test --gtest_brief=1 &&
  /workspace/ocudu-build/tests/unittests/security/security_test --gtest_brief=1 &&
  /workspace/ocudu-build/tests/unittests/security/iab_ipsec_xfrm_test --gtest_brief=1 &&
  /workspace/ocudu-build/tests/unittests/gateways/udp_network_gateway_test --gtest_brief=1 &&
  /workspace/ocudu-build/tests/unittests/apps/units/o_cu_cp/cu_cp/cu_cp_unit_config_validator_test --gtest_brief=1
"
```
**Expected Pass Criteria:** `defense_crypto_policy_test` (8/8), `macsec_protector_test` (5/5), `defense_transport_security_test` (2/2), `security_test` (61/61), `iab_ipsec_xfrm_test` (7/7), `udp_network_gateway_test` (10/10), `cu_cp_unit_config_validator_test` (14/14).

**Config `--dryrun` & Live Key-Redaction Verification:**
```bash
# 1. Verify CNSA 2.0 garrison CU-CP config passes full schema & security policy validation
docker exec ocudu-cu-cp /workspace/ocudu-build/apps/cu_cp/ocucp --dryrun \
  -c /workspace/ocudu/configs/defense/garrison_fips_cu_cp.yml

# 2. After running `make e2e-baseline`, confirm ZERO raw keys appear in CU-CP logs:
grep -E "K_gNB|RRC Integrity Key|RRC Encryption Key|UP Integrity Key|UP Encryption Key" logs/ocudu/cu_cp.log
# Expected output lines all contain: [REDACTED len=32 fp=<8-hex>]
```

---

### Workstream 2 — EW Resilience: Instant EMCON, LPI/LPD & Stealth Power (`DEF-EW-001` .. `DEF-EW-004`)

**What to verify:**
- `DEF-EW-001`: Switching to `rx_only_silent` zeroes all lower-PHY TX IQ ports, drives `rf_duplex_mode::rx_active`, keeps UL RX & TTI alive, pauses RLF KO accumulation during holdover, and resumes active UE contexts cleanly.
- `DEF-EW-002`: Runtime LPI SSB periodicity override (up to 160 ms), 64-bit SSB beam mask, SIB1 periodicity override, and on-demand SIB1 gating.
- `DEF-EW-003`: Runtime PUSCH/PUCCH closed-loop UL SINR target backoff & `f_cl`/`g_cl` power cap, plus coordinated DL RU TX gain backoff.
- `DEF-EW-004`: Runtime JSON commands `emcon_set`, `emcon_status`, `lpi_set`, `stealth_power_set` with strict input validation.

**Automated Unit Test Commands:**
```bash
docker exec ocudu-cu-cp bash -lc "
  cmake --build /workspace/ocudu-build --target \
    defense_emcon_lpi_test lower_phy_test common_scheduler_test sched_ue_context_test du_high_remote_commands_test -- -j4 &&
  /workspace/ocudu-build/tests/unittests/defense/defense_emcon_lpi_test --gtest_brief=1 &&
  /workspace/ocudu-build/tests/unittests/phy/lower/lower_phy_test --gtest_brief=1 &&
  /workspace/ocudu-build/tests/unittests/scheduler/common_scheduling/common_scheduler_test --gtest_brief=1 &&
  /workspace/ocudu-build/tests/unittests/scheduler/ue_context/sched_ue_context_test --gtest_brief=1
"
```
**Expected Pass Criteria:** `defense_emcon_lpi_test` (11/11), `lower_phy_test` (482/482), `common_scheduler_test` (1,137/1,137), `sched_ue_context_test` (182/182).

---

### Workstream 3 — EW Anti-Jam, Dynamic PRB Notching & Escape Agility (`DEF-AJ-001` .. `DEF-AJ-004`)

**What to verify:**
- `DEF-AJ-001`: Per-PRB EMA noise floor freezes on jammed PRBs, detects spikes >+12 dB over `detect_slots`, releases only after hysteresis clearance, correlates low-SINR PUSCH CRC bursts, and classifies `narrowband_jamming` vs `wideband_jamming`.
- `DEF-AJ-002`: Persistent `prb_notch_mask` in `carrier_subslot_resource_grid` blocks PDSCH/PUSCH/PUCCH allocations, survives `clear()` and `pucch_collision_manager::free()`, and protects SSB/CORESET#0 CRBs.
- `DEF-AJ-003`: EW OLLA applies MCS ceiling, 2x NACK step-down, and Rel-16 repetition boosting; `escape_channel_controller` selects highest-priority clean escape channel with anti-flap cooldown; ZMQ radio supports runtime TX/RX center-frequency retuning.
- `DEF-AJ-004`: Runtime JSON commands `antijam_notch_set`, `antijam_status`, `antijam_escape_trigger`.

**Automated Unit Test Commands:**
```bash
docker exec ocudu-cu-cp bash -lc "
  cmake --build /workspace/ocudu-build --target \
    defense_antijam_test scheduler_cell_resource_test ue_scheduler_test uci_pucch_sched_test scheduler_test radio_zmq_loopback_test -- -j4 &&
  /workspace/ocudu-build/tests/unittests/scheduler/defense_antijam_test --gtest_brief=1 &&
  /workspace/ocudu-build/tests/unittests/scheduler/cell/scheduler_cell_resource_test --gtest_brief=1 &&
  /workspace/ocudu-build/tests/unittests/scheduler/uci_and_pucch/uci_pucch_sched_test --gtest_brief=1 &&
  /workspace/ocudu-build/tests/unittests/radio/zmq/radio_zmq_loopback_test --gtest_brief=1
"
```
**Expected Pass Criteria:** `defense_antijam_test` (9/9), `scheduler_cell_resource_test` (124/124), `uci_pucch_sched_test` (231/231), `radio_zmq_loopback_test` (33/33).

---

### Workstream 4 — GNSS-Denied PNT Holdover & Anti-Spoofing (`DEF-PNT-001` .. `DEF-PNT-004`)

**What to verify:**
- `DEF-PNT-001`: Source priority `gnss_ptp -> csac_holdover -> ota_iab_sync -> freerun_degraded`, CSAC/OCXO/TCXO drift model, TS 38.104 ±1.5 µs budget countdown.
- `DEF-PNT-002`: Phase-step (>500 ns) and frequency-slew (>50 ppb/s) spoofing rejection, 60 s quarantine, 5-clean-sample recovery, zero corrupted offsets applied to lower-PHY SFN0.
- `DEF-PNT-003`: 70% budget TDD guard-expand alarm -> `degraded`; >100% budget -> `fault_blanked` RF blanking callback; `du_iab_manager::apply_timing_sync()` gating.
- `DEF-PNT-004`: DU `pnt:` YAML/CLI config + `pnt_status` and `pnt_source_override` JSON commands.

**Automated Unit Test Commands:**
```bash
docker exec ocudu-cu-cp bash -lc "
  cmake --build /workspace/ocudu-build --target \
    defense_timing_sync_supervisor_test du_iab_manager_test du_high_config_validator_test -- -j4 &&
  /workspace/ocudu-build/tests/unittests/du_manager/defense_timing_sync_supervisor_test --gtest_brief=1 &&
  /workspace/ocudu-build/tests/unittests/du_manager/du_iab_manager_test --gtest_brief=1
"
```
**Expected Pass Criteria:** `defense_timing_sync_supervisor_test` (9/9), `du_iab_manager_test` (15/15).

---

### Workstream 5 — DDIL Survivability, SATCOM, Mission QoS & UL-Heavy ISR TDD (`DEF-DDIL-001` .. `DEF-DDIL-004`)

**What to verify:**
- `DEF-DDIL-001`: With `amf_holdover_enabled: true`, N2 disconnect preserves active UE contexts/DRBs & cells, triggers async primary reconnect + backup IOPS AMF failover, and gracefully releases only on holdover timer expiry.
- `DEF-DDIL-002`: `terrestrial`, `leo_satcom`, `meo_satcom`, `geo_satcom` SCTP & RAN procedure timer presets scale monotonically and pass RFC 4960 / TS 38.331 validation.
- `DEF-DDIL-003`: Intra-UE and cross-UE ARP preemption evicts lowest-priority `is_preemptable` bearer for high-priority C2/MPS admission and rejects preemption of equal/higher-priority or non-preemptable bearers; SIB1 `uac_barr_info` roundtrips Access Identity 11-15 exemptions and updates live via `uac_barring_set`.
- `DEF-DDIL-004`: `isr_ul_heavy_5ms` (72.9% UL), `isr_ul_heavy_2p5ms` (62.9% UL), and `balanced_tactical_5ms` presets pass full DU config validation.

**Automated Unit Test Commands:**
```bash
docker exec ocudu-cu-cp bash -lc "
  cmake --build /workspace/ocudu-build --target \
    defense_ddil_test defense_uac_sib_test defense_isr_tdd_test cu_cp_test up_resource_manager_test sib_test -- -j4 &&
  /workspace/ocudu-build/tests/unittests/cu_cp/defense_ddil_test --gtest_brief=1 &&
  /workspace/ocudu-build/tests/unittests/du_manager/defense_uac_sib_test --gtest_brief=1 &&
  /workspace/ocudu-build/tests/unittests/apps/units/flexible_du/du_high/defense_isr_tdd_test --gtest_brief=1 &&
  /workspace/ocudu-build/tests/unittests/cu_cp/up_resource_manager/up_resource_manager_test --gtest_brief=1 &&
  /workspace/ocudu-build/tests/unittests/du_manager/sib_test --gtest_brief=1
"
```
**Expected Pass Criteria:** `defense_ddil_test` (8/8), `defense_uac_sib_test` (3/3), `defense_isr_tdd_test` (5/5), `up_resource_manager_test` (86/86), `sib_test` (3/3), plus `cu_cp_test` (420/420).

**Config `--dryrun` Verification:**
```bash
docker exec ocudu-cu-cp /workspace/ocudu-build/apps/cu_cp/ocucp --dryrun \
  -c /workspace/ocudu/configs/defense/tactical_ddil_cu_cp.yml
```

---

### Workstream 6 — Tactical Non-3GPP Spectrum, Hardened OAM & Health Watchdog (`DEF-SPEC-001`, `DEF-OAM-001` .. `DEF-OAM-002`)

**What to verify:**
- `DEF-SPEC-001`: `tactical_uhf_l_band` (501), `dod_s_band` (502), `dod_c_band` (503), and `nato_band_iv` (504) register cleanly in `band_helper`, pass ARFCN <-> frequency roundtrips, and reject out-of-band assignments.
- `DEF-OAM-001`: Legacy auth-off compatibility; auth-on fail-closed empty-creds check; constant-time bearer & MbedTLS HMAC-SHA256 verification with 30 s skew window; `viewer`/`operator`/`admin` RBAC + fail-closed unmapped policy; sliding-window rate limiter; redacted JSON SIEM/TAK `oam_audit` events.
- `DEF-OAM-002`: Watchdog transitions (`healthy -> degraded -> critical -> healthy`) with hysteresis on late-TX deadlines, executor stalls, and N2/E1/F1/OFH link drops; auto-recovery hooks; systemd `NOTIFY_SOCKET` datagrams; viewer-tier `defense_health` command.

**Automated Unit Test Commands:**
```bash
docker exec ocudu-cu-cp bash -lc "
  cmake --build /workspace/ocudu-build --target \
    tactical_bands_test band_helper_test defense_remote_control_test remote_command_dispatcher_test defense_watchdog_test du_high_config_validator_test -- -j4 &&
  /workspace/ocudu-build/tests/unittests/ran/tactical_bands_test --gtest_brief=1 &&
  /workspace/ocudu-build/tests/unittests/ran/band_helper_test --gtest_brief=1 &&
  /workspace/ocudu-build/tests/unittests/apps/services/remote_control/defense_remote_control_test --gtest_brief=1 &&
  /workspace/ocudu-build/tests/unittests/apps/services/remote_control/remote_command_dispatcher_test --gtest_brief=1 &&
  /workspace/ocudu-build/tests/unittests/apps/services/watchdog/defense_watchdog_test --gtest_brief=1 &&
  /workspace/ocudu-build/tests/unittests/apps/units/flexible_du/du_high/du_high_config_validator_test --gtest_brief=1
"
```
**Expected Pass Criteria:** `tactical_bands_test` (8/8), `band_helper_test` (49/49), `defense_remote_control_test` (8/8), `remote_command_dispatcher_test` (8/8), `defense_watchdog_test` (5/5), `du_high_config_validator_test` (25/25).

**Config `--dryrun` Verification (combines `nato_band_iv`, `isr_ul_heavy_5ms`, CSAC PNT, CSfC UDP MTU/DSCP, Hardened OAM):**
```bash
docker exec ocudu-du /workspace/ocudu-build/apps/du/odu --dryrun \
  -c /workspace/ocudu/configs/defense/tactical_ew_isr_du.yml
```

---

## 4. Live Runtime Verification via WebSocket Remote Control

When running `ocucp` or `odu` with `remote_control.enabled: true` (e.g., port `8001` on `ocudu-du`), operators can interactively test all 12 defense commands using `websocat` or a short Python `websockets` client.

Example HMAC-SHA256 signed command helper (when `remote_control.auth_enabled: true`):

```python
import hashlib, hmac, json, time

def sign_cmd(cmd_obj: dict, actor: str, secret: str) -> str:
    ts_ms = int(time.time() * 1000)
    msg = f"{cmd_obj['cmd']}:{ts_ms}".encode()
    sig = hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()
    payload = dict(cmd_obj, actor=actor, timestamp_ms=ts_ms, hmac=sig)
    return json.dumps(payload)
```

### Live Verification Command Checklist (DU WebSocket `ws://127.0.0.1:8001`)

1. **Query EMCON & PNT & Anti-Jam Baseline Status (`viewer`):**
   - `{"cmd": "emcon_status"}` -> verify `"mode": "active"`, `"tx_muted": false`
   - `{"cmd": "pnt_status"}` -> verify `"active_source"`, `"estimated_phase_error_ns"`, `"rf_blanked": false`
   - `{"cmd": "antijam_status", "cell_index": 0}` -> verify `"jammer_state": "clean"`
2. **Test LPI/LPD & Stealth Power (`operator`):**
   - `{"cmd": "lpi_set", "ssb_period_ms": 160, "ssb_beam_mask": 1, "sib1_period_ms": 160, "on_demand_sib1_only": true}`
   - `{"cmd": "stealth_power_set", "tx_backoff_db": 12.0, "ul_sinr_backoff_db": 6.0, "ul_power_cap_db": 0.0}`
   - Re-query `emcon_status` -> confirm updated LPI & backoff fields.
3. **Test Instant EMCON Silence & Resume (`operator`):**
   - `{"cmd": "emcon_set", "mode": "rx_only_silent", "holdover_ms": 30000}` -> confirm `"tx_muted": true` and `suppressed_slots` increments while active UE contexts remain preserved.
   - `{"cmd": "emcon_set", "mode": "active"}` -> confirm TX resumes without cell restart.
4. **Test Live Dynamic PRB Notching (`operator`):**
   - `{"cmd": "antijam_notch_set", "cell_index": 0, "mode": "manual", "ul_prbs": [26,27,28,29], "dl_prbs": [26,27,28,29]}`
   - Re-query `antijam_status` -> verify `[26, 27, 28, 29]` in `active_ul_notched_prbs` and `active_dl_notched_prbs`.
   - Restore auto mode: `{"cmd": "antijam_notch_set", "cell_index": 0, "mode": "auto"}`.
5. **Test Live SIB1 UAC Access-Identity Barring (`operator`):**
   - `{"cmd": "uac_barring_set", "enabled": true, "uac_barring_factor": "p00", "uac_barring_time_s": 64, "uac_barring_for_access_identity": "0000000", "per_cat_list": [3, 7]}`
   - Clear: `{"cmd": "uac_barring_set", "enabled": false}`.
6. **Test Emergency Zeroize Safety Gate (`admin` — destructive, run last):**
   - Send without confirm: `{"cmd": "emergency_zeroize"}` -> must return error and wipe nothing.
   - Send with confirm: `{"cmd": "emergency_zeroize", "confirm": true}` -> returns `"status": "zeroized"` and list of wiped key stores.

---

## 5. Live End-to-End 5G SA Regression Verification

Verify the integrated defense-ready binaries (`ocucp`, `ocuup`, `odu`) attach a live Duranta 5G NR UE through Intel Aether 5GC and pass user-plane traffic with 0% loss:

```bash
make e2e-baseline
```

**Expected Verification Output:**
- `[3/7] OK: CU-CP NGAP setup complete.`
- `[4/7] OK: CU-UP E1 setup complete. / OK: DU F1 setup and cell activation complete.`
- `[5/7] OK: Duranta UE obtained 10.45.0.x on oaitun_ue1.`
- `[6/7] 5 packets transmitted, 5 received, 0% packet loss` to `10.53.20.2`
- `[7/7] PCAP verification PASSED (NGSetup, F1Setup, Initial UL RRC Message Transfer)`
- `logs/ocudu/cu_cp.log` shows all derived keys redacted (`[REDACTED len=32 fp=...]`).
