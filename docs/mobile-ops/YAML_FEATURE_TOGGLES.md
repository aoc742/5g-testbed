# Complete YAML Feature Toggle Reference (All 38 Defense & Mobile Ops Features)

Every Defense (`DEF-*`, 23 requirements) and Mobile Network Operations (`MOB-*`, 15 requirements) feature can be individually enabled or disabled through standard YAML configuration files—with **zero plugin framework changes** and **100% baseline 5G SA compatibility** when omitted or set to `false`.

---

## 1. OCUDU CU-CP YAML Toggles (`cu_cp.yml`)

All defense/mobile toggles default to `false` (or `"standard"` / `"terrestrial"`).

```yaml
cu_cp:
  security:
    crypto_profile: cnsa_2_0            # DEF-SEC-001: standard (default) | fips_140_3 | cnsa_2_0
    redact_keys_in_logs: true           # DEF-SEC-002: false | true (mandatory true in FIPS/CNSA)
    emergency_zeroize_enabled: true     # DEF-SEC-002: false (default) | true (gates emergency_zeroize cmd)
    revocation_enabled: true            # MOB-ATT-001: false (default) | true (gates revoke_node/revocation_list)
    revocation_hmac_key: ""             # MOB-ATT-001: optional >=16-byte HMAC-SHA256 secret (redacted in dumps)

  ddil:
    amf_holdover_enabled: true          # DEF-DDIL-001: false (default) | true
    transport_profile: leo_satcom       # DEF-DDIL-002: terrestrial (default) | leo_satcom | meo_satcom | geo_satcom
    arp_preemption_enabled: true        # DEF-DDIL-003: false (default) | true

remote_control:
  enabled: true                         # DEF-OAM-001: false (default) | true
  auth_enabled: true                    # DEF-OAM-001: false (default) | true (Bearer/HMAC + RBAC)
  audit_log_enabled: true               # DEF-OAM-001: false (default) | true (SIEM/TAK JSON audit)

watchdog:
  enabled: true                         # DEF-OAM-002: false (default) | true (gates defense_watchdog & defense_health)
  node_id: tactical-cu-cp
  late_tx_window_ms: 1000
  degraded_late_tx_deadlines_per_period: 5
  max_late_tx_deadlines_per_period: 20
  degraded_executor_stall_ms: 500
  max_executor_stall_ms: 2000
  enable_systemd_notify: false
```

---

## 2. OCUDU DU / gNB YAML Toggles (`du.yml` / `gnb.yml`)

All defense/mobile toggles default to `false` (or omitted for optional presets).

```yaml
tactical_band_presets:                  # DEF-SPEC-001: omit for standard 3GPP bands
  - nato_band_iv
  - dod_s_band

f1u:
  socket:
    - bind_addr: 10.53.2.12
      udp:
        dscp: 46                        # DEF-SEC-004: optional DSCP marking
        csfc_mtu_clamp_bytes: 1280      # DEF-SEC-004: optional CSfC outer-tunnel MTU clamp

ru_ofh:                                 # Split 7.2x Open Fronthaul only
  cells:
    - macsec_enabled: true              # DEF-SEC-003: false (default) | true (L2 AES-256-GCM)
      macsec_sak_hex: "<64-hex-chars>"

cell_cfg:
  tdd_ul_dl_cfg:
    preset: isr_ul_heavy_5ms            # DEF-DDIL-004: omit for standard TDD pattern

pnt:
  enabled: true                         # DEF-PNT-001..004: false (default) | true (gates pnt_* OAM cmds)
  local_oscillator: csac                # csac | ocxo | tcxo
  csac_available: true
  blank_rf_on_budget_exceeded: true

defense:
  emergency_zeroize_enabled: true       # DEF-SEC-002: false (default) | true
  emcon_enabled: true                   # DEF-EW-001 / DEF-EW-004: false (default) | true (emcon_set/status)
  lpi_enabled: true                     # DEF-EW-002 / DEF-EW-004: false (default) | true (lpi_set)
  stealth_power_enabled: true           # DEF-EW-003 / DEF-EW-004: false (default) | true (stealth_power_set)
  antijam_enabled: true                 # DEF-AJ-001..004: false (default) | true (antijam_* cmds)
  uac_barring_enabled: true             # DEF-DDIL-003: false (default) | true (uac_barring_set)
  sync_hop_enabled: true                # MOB-RF-002: false (default) | true (sync_hop_schedule/status)
  tactical_son_enabled: true            # MOB-RF-001: false (default) | true (Tactical SON planner)
  tactical_son_pci_min: 1
  tactical_son_pci_max: 500
  tactical_son_cooldown_ms: 30000
  iab_reparent_enabled: true            # MOB-RF-003: false (default) | true (OTM IAB MBB re-parenting)
  iab_reparent_ttt_ms: 160
  iab_reparent_rsrp_hysteresis_db: 3.0
  ooda_enabled: true                    # MOB-ATT-002: false (default) | true (closed-loop EW OODA engine)
  ooda_action_cooldown_ms: 5000
  sidelink_enabled: true                # MOB-ATT-003: false (default) | true (PC5 Sidelink EMCON relay)
  sidelink_emcon_fallback_enabled: true

remote_control:
  enabled: true                         # DEF-OAM-001: false (default) | true
  auth_enabled: true                    # DEF-OAM-001: false (default) | true

watchdog:
  enabled: true                         # DEF-OAM-002: false (default) | true
  node_id: tactical-du
```

---

## 3. 5G-Testbed Mobile Ops YAML Toggles (`configs/mobile/`)

| Config File | YAML Toggle Key(s) | Requirement(s) | Behavior When `false` |
| :--- | :--- | :--- | :--- |
| `configs/mobile/pace_plan.yml` | `enabled` | `MOB-PACE-001` | Records link telemetry only; suppresses automatic PACE tier switching |
| `configs/mobile/pace_plan.yml` | `traffic_shedding.enabled` | `MOB-PACE-002` | Skips `tc`/`iptables` shedding command execution |
| `configs/mobile/pace_plan.yml` | `mcptt_roip_bridge.enabled`, `cot_compression_enabled` | `MOB-PACE-003` | Disables MCPTT/RoIP bridge and/or narrowband CoT compression |
| `configs/mobile/attrition_mesh.yml` | `election.enabled` | `MOB-MESH-001` | Disables autonomous leaderless donor election |
| `configs/mobile/attrition_mesh.yml` | `subscriber_crdt.enabled` | `MOB-MESH-002` | Skips CRDT subscriber/revocation merge processing |
| `configs/mobile/attrition_mesh.yml` | `dtn.enabled` | `MOB-MESH-003` | Rejects DTN bundle ingestion (`dtn_disabled_in_config`) |
| `configs/mobile/mission_manifest.example.yml` | `features.cu_cp.*`, `features.du.*`, `features.services.*` | `MOB-OPS-001..003` | Master mission toggle matrix rendered into `cu_cp.yml` & `du.yml` by `zero_touch_boot.py`; `SoldierC2App(enabled=False)` returns HTTP 503 and `ABRecoveryManager(enabled=False)` suppresses auto-rollback |

---

## 4. Verification

```bash
# OCUDU config schema, validator & watchdog YAML toggle tests + reference --dryrun checks
make verify-defense-configs
docker exec ocudu-cu-cp bash -lc '/workspace/ocudu-build/tests/unittests/apps/units/o_cu_cp/cu_cp/cu_cp_unit_config_validator_test --gtest_brief=1 && \
  /workspace/ocudu-build/tests/unittests/apps/units/flexible_du/du_high/du_high_config_validator_test --gtest_brief=1 && \
  /workspace/ocudu-build/tests/unittests/apps/services/watchdog/defense_watchdog_test --gtest_brief=1'

# 5G-Testbed Mobile Ops + YAML feature toggle pytest suite (60 tests)
make test-mobile-ops-services
```
