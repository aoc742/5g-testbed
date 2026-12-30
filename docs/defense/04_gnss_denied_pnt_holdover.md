# Workstream 4: GNSS-Denied PNT Timing Holdover, Spoofing Detection & Graceful Sync Degradation

## 1. Overview & Architecture

Tactical 5G NR TDD deployments require tight inter-node synchronization (3GPP TS 38.104, Section 6.5.3 specifies a `+/-1.5 us` time alignment budget for TDD operation) to avoid DL-to-UL cross-link interference across adjacent cells and IAB nodes. In GNSS-contested or GNSS-denied environments, relying on a single unverified GNSS/PTP clock exposes the RAN to abrupt spoofing/meaconing jumps and unmitigated holdover drift.

This workstream introduces a deterministic, thread-safe defense PNT timing supervision subsystem in OCUDU (`ocudu::defense::timing_sync_supervisor`) with end-to-end integration across DU-high configuration, the DU IAB OTA timing bridge, and runtime JSON remote control.

### Component Architecture

```text
  +--------------------+   +------------------+   +-------------------------+
  | GNSS / PTP Input   |   | CSAC / OCXO      |   | Colocated IAB-MT IPC    |
  | on_gnss_ptp_sample |   | on_csac_health   |   | du_iab_manager::        |
  +---------+----------+   +--------+---------+   | apply_timing_sync()     |
            |                       |             +------------+------------+
            v                       v                          |
  +------------------------------------------------------------v------------+
  |            ocudu::defense::timing_sync_supervisor (ocudu_ran)           |
  |                                                                         |
  |  1. Anti-Spoofing & Anomaly Gate (DEF-PNT-002)                          |
  |     - Phase step jump check (|dt_gnss - dt_local| > max_phase_step_ns)  |
  |     - Frequency-offset slew check (> max_freq_slew_ppb_per_s)           |
  |     - Quarantine window (spoof_quarantine_duration) + N clean samples   |
  |                                                                         |
  |  2. Prioritized Source Hierarchy (DEF-PNT-001)                          |
  |     gnss_ptp  -->  csac_holdover  -->  ota_iab_sync  --> freerun_degraded
  |                                                                         |
  |  3. Oscillator Drift & Budget Model (DEF-PNT-001 / DEF-PNT-003)         |
  |     - CSAC (0.05 ppb) / OCXO (5.0 ppb) / TCXO (50.0 ppb) + linear aging |
  |     - >= 70% budget -> degraded + on_guard_expand_recommended callback  |
  |     - > 100% budget -> fault_blanked + on_rf_blanking_change(true)      |
  +-----+----------------------------+-------------------------------+------+
        |                            |                               |
        v                            v                               v
  RU SFN0 Fine Offset       Policy Callbacks                JSON Remote Control
  (gated apply_to_phy)      (TDD guard expand /             pnt_status &
                             RF TX blanking)                pnt_source_override
```

### State Machine & Source Priority

| Priority | Source (`timing_sync_source`) | Nominal State (`timing_sync_state`) | Drift Rate Behavior |
| :--- | :--- | :--- | :--- |
| 1 (Highest) | `gnss_ptp` | `locked` | External lock (`0.0` ppb net drift; phase error reset to `0.0` ns). |
| 2 | `csac_holdover` | `holdover` | Local disciplined oscillator (`csac_drift_ppb` default `0.05` ppb or `ocxo_drift_ppb` `5.0` ppb). |
| 3 | `ota_iab_sync` | `ota_assisted` | Bounded by `ota_residual_uncertainty_ns` (default `250.0` ns) on each clean OTA update. |
| 4 (Lowest) | `freerun_degraded` | `degraded` | Local board TCXO (`tcxo_drift_ppb` default `50.0` ppb). |

Protection transitions override the nominal source state whenever cumulative phase error grows:
- **`estimated_phase_error_ns >= guard_expand_threshold_ratio * phase_error_budget_ns`** (default `70%` = `1050` ns for a `1500` ns budget): enters `degraded`, sets `guard_expand_recommended = true`, and invokes `on_guard_expand_recommended` once per excursion.
- **`estimated_phase_error_ns > phase_error_budget_ns`** (default `> 1500` ns) with `blank_rf_on_budget_exceeded: true`: enters `fault_blanked`, sets `rf_blanked = true`, suppresses lower-PHY timing actuation, and invokes `on_rf_blanking_change(true, status)`. Recovering a valid synchronized source disengages blanking and invokes `on_rf_blanking_change(false, status)`.

### Anti-Spoofing & Quarantine Recovery (`DEF-PNT-002`)

On each GNSS/PTP sample `(now, gnss_ref_time_ns, locked)`:
1. Computes local monotonic delta `dt_local_ns` and external GNSS/PTP delta `dt_gnss_ns` relative to the last clean baseline.
2. Computes `phase_step_ns = dt_gnss_ns - dt_local_ns`, instantaneous frequency offset `freq_ppb = phase_step_ns / dt_s`, and slew rate `|freq_ppb - prev_freq_ppb| / dt_s`.
3. Rejects any sample exceeding `max_phase_step_ns` (default `500` ns) or `max_freq_slew_ppb_per_s` (default `50.0` ppb/s), emits an error-level structured audit log (`event=PNT_GNSS_SPOOF_DETECTED`), increments `spoofing_events_detected`, quarantines `gnss_ptp` for `spoof_quarantine_duration` (default `60000` ms), and immediately falls back to `csac_holdover` / `ota_iab_sync` / `freerun_degraded` without modifying lower-PHY SFN0 timing.
4. After quarantine expires, requires `recovery_clean_samples` (default `5`) consecutive clean samples consistent with both the local CSAC-projected baseline and consecutive step/slew bounds before re-locking onto `gnss_ptp`. Persistent spoofed bias re-triggers quarantine.

### DU/IAB Timing Bridge Wiring (`DEF-PNT-003`)

- `du_manager_impl` instantiates `timing_sync_supervisor` from `du_high_ran_config::pnt` and exposes it through `du_manager::get_timing_sync_supervisor()` and `du_high::get_timing_sync_supervisor()`.
- When `du_iab_manager` is active, `du_manager_impl` attaches the supervisor via `du_iab_manager::set_timing_sync_supervisor(...)`.
- `du_iab_manager::apply_timing_sync()` submits `total_advance_ns = ta_ns / 2 + t_delta_ns` to `timing_sync_supervisor::on_ota_sync_sample(...)`. Anomalous OTA jumps (`> max_ota_phase_step_ns` or excessive slew), updates while a higher-priority source (`gnss_ptp` or `csac_holdover`) is active, or updates during `fault_blanked` are blocked from reaching `iab_ru_timing_sync_handler::set_sfn0_fine_offset()`.
- On UHD hardware platforms (optional external integration), GPSDO/PTP time polling can feed `timing_sync_supervisor::on_gnss_ptp_sample()` directly while keeping all core logic and unit tests completely independent of `libuhd-dev`.

---

## 2. Operator Configuration & Usage

### YAML Configuration (`odu` / `gnb` config file)

Add the `pnt:` block to the DU YAML configuration (all fields are optional and default to tactical CSAC + 3GPP TS 38.104 TDD `+/-1.5 us` values):

```yaml
pnt:
  local_oscillator: csac            # csac | ocxo | tcxo
  csac_available: true              # false for OTA-only IAB-DU without CSAC
  csac_drift_ppb: 0.05              # 0.05 ppb -> ~8.33 hours to 1500 ns budget
  ocxo_drift_ppb: 5.0               # 5.0 ppb -> 5 minutes to 1500 ns budget
  tcxo_drift_ppb: 50.0              # 50.0 ppb -> 30 seconds to 1500 ns budget
  drift_aging_ppb_per_day: 0.0      # Optional linear aging term (ppb/day)
  phase_error_budget_ns: 1500.0     # TS 38.104 Section 6.5.3 TDD +/-1.5 us budget
  ota_residual_uncertainty_ns: 250.0
  max_phase_step_ns: 500            # Abrupt GNSS/PTP step-jump rejection threshold
  max_freq_slew_ppb_per_s: 50.0     # Meaconing frequency-slew rejection threshold
  max_ota_phase_step_ns: 500        # OTA IAB step-jump rejection threshold
  spoof_quarantine_ms: 60000        # 60 s GNSS quarantine after spoof detection
  recovery_clean_samples: 5         # Consecutive clean samples to re-lock
  gnss_sample_timeout_ms: 5000      # GNSS loss detection timeout
  ota_sample_timeout_ms: 5000       # OTA IAB staleness timeout
  guard_expand_threshold_ratio: 0.70
  blank_rf_on_budget_exceeded: true # Engage fault_blanked RF blanking > 100% budget
```

### CLI Overrides

```bash
odu -c /etc/ocudu/du.yml \
  pnt --local_oscillator csac \
      --phase_error_budget_ns 1500 \
      --max_phase_step_ns 500 \
      --spoof_quarantine_ms 60000 \
      --blank_rf_on_budget_exceeded true
```

### Runtime Remote Control Commands (WebSocket JSON API)

Both commands are automatically registered in `make_o_du_high_unit()` when the remote control server is enabled (`remote_control.enabled: true`).

#### 1. Query PNT Status (`pnt_status`)

Request:
```json
{
  "cmd": "pnt_status"
}
```

Example Response:
```json
{
  "active_source": "csac_holdover",
  "override_source": "auto",
  "state": "holdover",
  "holdover_elapsed_ms": 10000,
  "estimated_phase_error_ns": 50.0,
  "phase_error_budget_ns": 1500.0,
  "budget_remaining_pct": 96.66666666666667,
  "time_to_budget_exceeded_ms": 290000,
  "active_drift_ppb": 5.0,
  "spoofing_events_detected": 1,
  "ota_anomalies_detected": 0,
  "gnss_healthy": false,
  "csac_healthy": true,
  "ota_healthy": false,
  "gnss_quarantined": true,
  "quarantine_remaining_ms": 50000,
  "recovery_clean_count": 0,
  "recovery_required_samples": 5,
  "guard_expand_recommended": false,
  "rf_blanked": false
}
```

#### 2. Override Timing Source / Clear Quarantine (`pnt_source_override`)

Request (force OTA IAB sync):
```json
{
  "cmd": "pnt_source_override",
  "source": "ota_iab_sync",
  "clear_quarantine": false
}
```

Request (restore automatic priority selection and clear GNSS quarantine after operator verification):
```json
{
  "cmd": "pnt_source_override",
  "source": "auto",
  "clear_quarantine": true
}
```

Valid `source` values: `"auto"`, `"gnss_ptp"`, `"csac_holdover"`, `"ota_iab_sync"`, `"freerun_degraded"`.
Note: Overriding `source` to `"gnss_ptp"` with `"clear_quarantine": false` while GNSS is quarantined keeps the DU on a safe fallback source until quarantine expires or an operator explicitly sets `"clear_quarantine": true`.

---

## 3. Requirements Traceability Table

| Requirement ID | Description | Source Files | Test Cases (`defense_timing_sync_supervisor_test`) | Verification Result |
| :--- | :--- | :--- | :--- | :--- |
| `DEF-PNT-001` | Multi-source prioritized timing hierarchy (`gnss_ptp` -> `csac_holdover` -> `ota_iab_sync` -> `freerun_degraded`), explicit operating states, oscillator drift/aging model, and phase error budget countdown. | `include/ocudu/ran/defense/timing_sync_supervisor.h`, `lib/ran/defense/timing_sync_supervisor.cpp`, `lib/ran/CMakeLists.txt` | `def_pnt_001_priority_hierarchy_and_automatic_fallback`, `def_pnt_001_holdover_drift_accumulation_and_budget_countdown` | PASS (2/2) |
| `DEF-PNT-002` | GNSS/PTP spoofing & meaconing detection (phase step jump `> max_phase_step_ns`, frequency slew rate `> max_freq_slew_ppb_per_s`), quarantine enforcement, audit logging, fallback without corrupting PHY timing, and N-sample clean recovery. | `include/ocudu/ran/defense/timing_sync_supervisor.h`, `lib/ran/defense/timing_sync_supervisor.cpp` | `def_pnt_002_gnss_phase_step_jump_spoofing_rejected_and_quarantined`, `def_pnt_002_gnss_frequency_slew_meaconing_spoofing_rejected`, `def_pnt_002_quarantine_enforcement_and_clean_sample_recovery` | PASS (3/3) |
| `DEF-PNT-003` | Graceful timing degradation (70% TDD guard-expand alarm -> `degraded`, >100% budget -> `fault_blanked` RF blanking callback) and DU/IAB timing bridge gating in `du_iab_manager::apply_timing_sync`. | `include/ocudu/ran/defense/timing_sync_supervisor.h`, `lib/ran/defense/timing_sync_supervisor.cpp`, `lib/du/du_high/iab/du_iab_manager.{h,cpp}`, `lib/du/du_high/du_manager/du_manager_impl.{h,cpp}`, `lib/du/du_high/du_high_impl.{h,cpp}` | `def_pnt_003_guard_expand_at_70_pct_and_rf_blanking_above_100_pct`, `def_pnt_003_blank_rf_disabled_stays_degraded_without_blanking`, `def_pnt_003_du_iab_manager_timing_bridge_gating` | PASS (3/3) |
| `DEF-PNT-004` | Runtime defense PNT JSON remote commands (`pnt_status`, `pnt_source_override`), YAML/CLI config schema, and `o_du_high_unit_factory` registration. | `apps/units/flexible_o_du/o_du_high/du_high/commands/defense_pnt_remote_commands.{h,cpp}`, `apps/units/flexible_o_du/o_du_high/o_du_high_unit_factory.cpp`, `apps/units/flexible_o_du/o_du_high/du_high/du_high_config*.{h,cpp}` | `def_pnt_004_remote_commands_status_override_and_validation` | PASS (1/1) |

### Full Regression Verification (`ocudu-dev:ubuntu24.04`)

| Test Target | Passed / Total | Status |
| :--- | :--- | :--- |
| `defense_timing_sync_supervisor_test` | 9 / 9 | PASS |
| `du_iab_manager_test` | 15 / 15 | PASS |
| `lower_phy_test` | 482 / 482 | PASS |
| `du_high_remote_commands_test` | 56 / 56 | PASS |
| `du_high_config_validator_test` | 23 / 23 | PASS |
| **Total** | **585 / 585** | **PASS (100%)** |


---

## Enabling & Disabling via YAML Configuration

All Workstream 4 GNSS-Denied PNT features (`DEF-PNT-001..004`) default to `false` and are toggled under `pnt:` in `du.yml` / `gnb.yml` (see [YAML_FEATURE_TOGGLES.md](../mobile-ops/YAML_FEATURE_TOGGLES.md)):

```yaml
pnt:
  enabled: true                       # DEF-PNT-001..004 (set false to disable pnt_status/pnt_source_override)
  blank_rf_on_budget_exceeded: true   # DEF-PNT-003 (set false to stay degraded without RF blanking)
```
