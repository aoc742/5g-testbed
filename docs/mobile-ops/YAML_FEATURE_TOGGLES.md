# Complete YAML Feature Toggle Guide — Enabling & Disabling All 38 Features

Every **Defense (`DEF-*`, 23 requirements)** and **Mobile Network Operations (`MOB-*`, 15 requirements)** capability across **OCUDU** (`src/ocudu`) and **5G-Testbed** (`configs/mobile/`) can be individually enabled or disabled via standard YAML configuration files—with **zero plugin framework changes** and **100% baseline 5G SA compatibility** when omitted or set to `false`.

---

## 1. Master Per-Feature Enable / Disable Lookup Table (All 38 Features)

### A. OCUDU Defense Features (`23 DEF-*` Requirements)

| Req ID | Feature | Config File | How to Enable (YAML) | How to Disable (YAML) | Default |
| :--- | :--- | :--- | :--- | :--- | :---: |
| `DEF-SEC-001` | FIPS 140-3 / CNSA 2.0 AES-only AS crypto policy | `cu_cp.yml` | `cu_cp.security.crypto_profile: fips_140_3` or `cnsa_2_0` | `cu_cp.security.crypto_profile: standard` | `standard` |
| `DEF-SEC-002` | Key log redaction & `emergency_zeroize` OAM command | `cu_cp.yml` / `du.yml` | `cu_cp.security.redact_keys_in_logs: true`, `cu_cp.security.emergency_zeroize_enabled: true`, `defense.emergency_zeroize_enabled: true` | Set `redact_keys_in_logs: false` (in `standard` profile) and `emergency_zeroize_enabled: false` *(note: destructor RAM zeroization is always-on)* | `redact: true`, `zeroize_cmd: false` |
| `DEF-SEC-003` | Split 7.2x Open Fronthaul L2 MACsec AES-256-GCM | `du.yml` / `gnb.yml` | `ru_ofh.cells[].macsec_enabled: true` + `macsec_sak_hex` | `ru_ofh.cells[].macsec_enabled: false` | `false` |
| `DEF-SEC-004` | CSfC DTLS policy, UDP MTU clamp & DSCP preservation | `cu_cp.yml` / `cu_up.yml` / `du.yml` | Set `udp.csfc_mtu_clamp_bytes: 1280`, `udp.dscp: 46`, `dtls.crypto_profile: cnsa_2_0` | Omit `csfc_mtu_clamp_bytes` / `dscp`, set `dtls.crypto_profile: standard` | Off / `standard` |
| `DEF-EW-001` | Instant EMCON zero-emission RF silence & RLF holdover | `du.yml` / `gnb.yml` | `defense.emcon_enabled: true` | `defense.emcon_enabled: false` | `false` |
| `DEF-EW-002` | LPI/LPD SSB duty-cycle reduction & on-demand SIB1 | `du.yml` / `gnb.yml` | `defense.lpi_enabled: true` | `defense.lpi_enabled: false` | `false` |
| `DEF-EW-003` | Stealth UL/DL TX power backoff & cap | `du.yml` / `gnb.yml` | `defense.stealth_power_enabled: true` | `defense.stealth_power_enabled: false` | `false` |
| `DEF-EW-004` | EW/EMCON/LPI/Stealth JSON OAM commands | `du.yml` / `gnb.yml` | `remote_control.enabled: true` + `defense.{emcon,lpi,stealth_power}_enabled: true` | Set each `defense.*_enabled: false` (or `remote_control.enabled: false`) | `false` |
| `DEF-AJ-001` | Per-PRB UL interference & narrowband/wideband jammer monitor | `du.yml` / `gnb.yml` | `defense.antijam_enabled: true` | `defense.antijam_enabled: false` | `false` |
| `DEF-AJ-002` | Dynamic persistent PRB notching in MAC `resource_grid` | `du.yml` / `gnb.yml` | `defense.antijam_enabled: true` | `defense.antijam_enabled: false` | `false` |
| `DEF-AJ-003` | EW-adaptive link adaptation & escape-channel retune | `du.yml` / `gnb.yml` | `defense.antijam_enabled: true` | `defense.antijam_enabled: false` | `false` |
| `DEF-AJ-004` | Anti-jam remote commands (`antijam_*`) | `du.yml` / `gnb.yml` | `remote_control.enabled: true` + `defense.antijam_enabled: true` | `defense.antijam_enabled: false` | `false` |
| `DEF-PNT-001` | Multi-source PNT timing hierarchy & oscillator holdover | `du.yml` / `gnb.yml` | `pnt.enabled: true` + `pnt.local_oscillator: csac\|ocxo\|tcxo` | `pnt.enabled: false` | `false` |
| `DEF-PNT-002` | GNSS/PTP spoofing & meaconing quarantine | `du.yml` / `gnb.yml` | `pnt.enabled: true` + `pnt.max_phase_step_ns` / `max_freq_slew_ppb_per_s` | `pnt.enabled: false` | `false` |
| `DEF-PNT-003` | Guard-expand alarm & `fault_blanked` RF blanking | `du.yml` / `gnb.yml` | `pnt.enabled: true` + `pnt.blank_rf_on_budget_exceeded: true` | `pnt.enabled: false` (or `blank_rf_on_budget_exceeded: false`) | `false` |
| `DEF-PNT-004` | PNT remote commands (`pnt_status`, `pnt_source_override`) | `du.yml` / `gnb.yml` | `remote_control.enabled: true` + `pnt.enabled: true` | `pnt.enabled: false` | `false` |
| `DEF-DDIL-001` | Autonomous edge AMF holdover & backup AMF failover | `cu_cp.yml` | `cu_cp.ddil.amf_holdover_enabled: true` | `cu_cp.ddil.amf_holdover_enabled: false` | `false` |
| `DEF-DDIL-002` | SATCOM LEO/MEO/GEO SCTP & RAN timer scaling | `cu_cp.yml` | `cu_cp.ddil.transport_profile: leo_satcom\|meo_satcom\|geo_satcom` | `cu_cp.ddil.transport_profile: terrestrial` | `terrestrial` |
| `DEF-DDIL-003` | Mission ARP preemption & live SIB1 UAC barring | `cu_cp.yml` & `du.yml` | `cu_cp.ddil.arp_preemption_enabled: true` (CU-CP) & `defense.uac_barring_enabled: true` (DU) | `cu_cp.ddil.arp_preemption_enabled: false` & `defense.uac_barring_enabled: false` | `false` |
| `DEF-DDIL-004` | Uplink-heavy tactical ISR TDD pattern presets | `du.yml` / `gnb.yml` | `cell_cfg.tdd_ul_dl_cfg.preset: isr_ul_heavy_5ms\|isr_ul_heavy_2p5ms\|balanced_tactical_5ms` | Omit `preset` (uses standard 3GPP TDD pattern) | Omitted |
| `DEF-SPEC-001` | Tactical / NATO / DoD non-3GPP spectrum presets | `du.yml` / `gnb.yml` | `tactical_band_presets: [nato_band_iv, dod_s_band, dod_c_band, tactical_uhf_l_band]` | Omit `tactical_band_presets` or set `[]` | `[]` |
| `DEF-OAM-001` | Hardened OAM auth (Bearer/HMAC), RBAC, rate limit, SIEM audit | `cu_cp.yml` / `du.yml` / `gnb.yml` | `remote_control.enabled: true`, `remote_control.auth_enabled: true`, `remote_control.audit_log_enabled: true` | `remote_control.auth_enabled: false`, `audit_log_enabled: false` (or `remote_control.enabled: false`) | `false` |
| `DEF-OAM-002` | Defense health watchdog, systemd notify & `defense_health` cmd | `cu_cp.yml` / `du.yml` / `gnb.yml` | `watchdog.enabled: true` | `watchdog.enabled: false` | `false` |

---

### B. OCUDU Mobile Ops Features (`6 MOB-*` Requirements in `src/ocudu`)

| Req ID | Feature | Config File | How to Enable (YAML) | How to Disable (YAML) | Default |
| :--- | :--- | :--- | :--- | :--- | :---: |
| `MOB-RF-001` | Autonomous RF self-planning (Tactical SON) | `du.yml` / `gnb.yml` | `defense.tactical_son_enabled: true` (+ `tactical_son_pci_min/max`, `cooldown_ms`) | `defense.tactical_son_enabled: false` | `false` |
| `MOB-RF-002` | SFN-aligned synchronized bubble frequency hopping | `du.yml` / `gnb.yml` | `defense.sync_hop_enabled: true` (gates `sync_hop_schedule`/`sync_hop_status`) | `defense.sync_hop_enabled: false` | `false` |
| `MOB-RF-003` | Autonomous OTM multi-hop IAB MBB re-parenting & Doppler comp | `du.yml` / `gnb.yml` | `defense.iab_reparent_enabled: true` (+ `iab_reparent_ttt_ms`, `rsrp_hysteresis_db`) | `defense.iab_reparent_enabled: false` | `false` |
| `MOB-ATT-001` | Compromised-node HMAC signed remote stun/kill revocation | `cu_cp.yml` / `gnb.yml` | `cu_cp.security.revocation_enabled: true` (+ optional `revocation_hmac_key`) | `cu_cp.security.revocation_enabled: false` | `false` |
| `MOB-ATT-002` | Autonomous closed-loop EW OODA policy engine | `du.yml` / `gnb.yml` | `defense.ooda_enabled: true` (+ `ooda_action_cooldown_ms`) | `defense.ooda_enabled: false` | `false` |
| `MOB-ATT-003` | 5G NR PC5 Sidelink EMCON Mode-2 U2N relay controller | `du.yml` / `gnb.yml` | `defense.sidelink_enabled: true` (+ `sidelink_emcon_fallback_enabled: true`) | `defense.sidelink_enabled: false` | `false` |

---

### C. 5G-Testbed Mobile Ops Features (`9 MOB-*` Requirements in `configs/mobile/`)

| Req ID | Feature | Config File | How to Enable (YAML) | How to Disable (YAML) | Default |
| :--- | :--- | :--- | :--- | :--- | :---: |
| `MOB-PACE-001` | Automated multi-transport PACE engine (P/A/C/E) | `configs/mobile/pace_plan.yml` | `enabled: true` | `enabled: false` (records telemetry only; suppresses failover) | `true` |
| `MOB-PACE-002` | Application-aware DSCP/`tc` priority traffic shedding | `configs/mobile/pace_plan.yml` | `traffic_shedding.enabled: true` | `traffic_shedding.enabled: false` (executes 0 `tc`/`iptables` commands) | `true` |
| `MOB-PACE-003` | MCPTT floor server, UDP RoIP bridge & lossless CoT codec | `configs/mobile/pace_plan.yml` | `mcptt_roip_bridge.enabled: true`, `mcptt_roip_bridge.cot_compression_enabled: true` | `mcptt_roip_bridge.enabled: false`, `cot_compression_enabled: false` | `true` |
| `MOB-MESH-001` | Leaderless weighted Donor/CU-CP failover (`3->2->1`) | `configs/mobile/attrition_mesh.yml` | `election.enabled: true` | `election.enabled: false` | `true` |
| `MOB-MESH-002` | Offline subscriber CRDT & revocation-wins sync | `configs/mobile/attrition_mesh.yml` | `subscriber_crdt.enabled: true` | `subscriber_crdt.enabled: false` | `true` |
| `MOB-MESH-003` | RFC 9171 priority DTN bundle store-and-forward router | `configs/mobile/attrition_mesh.yml` | `dtn.enabled: true` | `dtn.enabled: false` (rejects bundle ingestion with `dtn_disabled_in_config`) | `true` |
| `MOB-OPS-001` | Encrypted Mission Data Load (`.mdl`) zero-touch boot | `configs/mobile/mission_manifest.example.yml` | Use `features.cu_cp.*`, `features.du.*`, `features.services.*` in MDL manifest | Flip any flag in `features.*` to `false` (or boot static YAML without MDL) | `true` |
| `MOB-OPS-002` | Soldier Push-Button Battle-Drill C2 Console & TAK overlay | `configs/mobile/mission_manifest.example.yml` | `features.services.soldier_c2_console_enabled: true` (`SoldierC2App(enabled=True)`) | `features.services.soldier_c2_console_enabled: false` (`SoldierC2App(enabled=False)` returns HTTP 503) | `true` |
| `MOB-OPS-003` | Immutable A/B dual-slot image watchdog & rollback | `configs/mobile/mission_manifest.example.yml` | `features.services.ab_recovery_enabled: true` (`ABRecoveryManager(enabled=True)`) | `features.services.ab_recovery_enabled: false` (`ABRecoveryManager(enabled=False)` suppresses rollback) | `true` |

---

## 2. Copy-Paste YAML Examples

### OCUDU CU-CP (`cu_cp.yml`)
```yaml
cu_cp:
  security:
    crypto_profile: cnsa_2_0            # DEF-SEC-001: standard | fips_140_3 | cnsa_2_0
    redact_keys_in_logs: true           # DEF-SEC-002
    emergency_zeroize_enabled: true     # DEF-SEC-002
    revocation_enabled: true            # MOB-ATT-001
    revocation_hmac_key: ""             # MOB-ATT-001 (>=16 bytes if set; redacted in YAML dumps)

  ddil:
    amf_holdover_enabled: true          # DEF-DDIL-001
    transport_profile: leo_satcom       # DEF-DDIL-002: terrestrial | leo_satcom | meo_satcom | geo_satcom
    arp_preemption_enabled: true        # DEF-DDIL-003

remote_control:
  enabled: true                         # DEF-OAM-001
  auth_enabled: true                    # DEF-OAM-001
  audit_log_enabled: true               # DEF-OAM-001

watchdog:
  enabled: true                         # DEF-OAM-002
  node_id: tactical-cu-cp
```

### OCUDU DU / gNB (`du.yml` / `gnb.yml`)
```yaml
tactical_band_presets:                  # DEF-SPEC-001 (omit to disable)
  - nato_band_iv
  - dod_s_band

f1u:
  socket:
    - bind_addr: 10.53.2.12
      udp:
        dscp: 46                        # DEF-SEC-004 (omit to disable)
        csfc_mtu_clamp_bytes: 1280      # DEF-SEC-004 (omit to disable)

ru_ofh:                                 # Split 7.2x Open Fronthaul only
  cells:
    - macsec_enabled: true              # DEF-SEC-003
      macsec_sak_hex: "<64-hex-chars>"

cell_cfg:
  tdd_ul_dl_cfg:
    preset: isr_ul_heavy_5ms            # DEF-DDIL-004 (omit for standard 3GPP TDD)

pnt:
  enabled: true                         # DEF-PNT-001..004
  local_oscillator: csac
  csac_available: true
  blank_rf_on_budget_exceeded: true

defense:
  emergency_zeroize_enabled: true       # DEF-SEC-002
  emcon_enabled: true                   # DEF-EW-001 / DEF-EW-004
  lpi_enabled: true                     # DEF-EW-002 / DEF-EW-004
  stealth_power_enabled: true           # DEF-EW-003 / DEF-EW-004
  antijam_enabled: true                 # DEF-AJ-001..004
  uac_barring_enabled: true             # DEF-DDIL-003
  sync_hop_enabled: true                # MOB-RF-002
  tactical_son_enabled: true            # MOB-RF-001
  tactical_son_pci_min: 1
  tactical_son_pci_max: 500
  tactical_son_cooldown_ms: 30000
  iab_reparent_enabled: true            # MOB-RF-003
  iab_reparent_ttt_ms: 160
  iab_reparent_rsrp_hysteresis_db: 3.0
  ooda_enabled: true                    # MOB-ATT-002
  ooda_action_cooldown_ms: 5000
  sidelink_enabled: true                # MOB-ATT-003
  sidelink_emcon_fallback_enabled: true

remote_control:
  enabled: true                         # DEF-OAM-001
  auth_enabled: true                    # DEF-OAM-001

watchdog:
  enabled: true                         # DEF-OAM-002
  node_id: tactical-du
```

---

## 3. Verification Commands

```bash
# 1. Verify OCUDU config schema, validator & watchdog YAML toggle unit tests + --dryrun reference configs
make verify-defense-configs
docker exec ocudu-cu-cp bash -lc '/workspace/ocudu-build/tests/unittests/apps/units/o_cu_cp/cu_cp/cu_cp_unit_config_validator_test --gtest_brief=1 && \
  /workspace/ocudu-build/tests/unittests/apps/units/flexible_du/du_high/du_high_config_validator_test --gtest_brief=1 && \
  /workspace/ocudu-build/tests/unittests/apps/services/watchdog/defense_watchdog_test --gtest_brief=1'

# 2. Verify all 5G-Testbed Mobile Ops + YAML toggle pytest cases (60 tests)
make test-mobile-ops-services
```
