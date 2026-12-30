# Workstream 6: Tactical Non-3GPP/NATO Spectrum Presets, Hardened Defense OAM Remote Control & Health Watchdog

This document describes the architecture, configuration, operator workflows, SIEM/TAK JSON schemas, and verification traceability for:

- **`DEF-SPEC-001`**: Tactical / NATO / DoD non-3GPP spectrum presets and `band_helper` registry integration.
- **`DEF-OAM-001`**: Hardened defense OAM remote control with constant-time bearer and MbedTLS HMAC-SHA256 authentication, fail-closed RBAC, sliding-window rate limiting, and redacted SIEM/TAK JSON audit logging.
- **`DEF-OAM-002`**: Defense operational health watchdog with real-time late-TX deadline tracking, task executor stall detection, RAN link monitoring, hysteresis-controlled state transitions, auto-recovery hooks, systemd `NOTIFY_SOCKET` reporting, and the `defense_health` remote command.

---

## 1. Architecture Overview

### 1.1 Tactical Spectrum Presets (`DEF-SPEC-001`)

`include/ocudu/ran/tactical_bands.h` and `lib/ran/tactical_bands.cpp` (compiled into `ocudu_ran`) define four pre-validated non-3GPP spectrum presets built directly on `band_helper::custom_band_config` and registered through `band_helper::register_custom_bands(...)`.

| Preset Name | Band Number | Frequency Range | Duplex | SCS / SSB Pattern | Channel Raster (`delta_f_rast`) | DL ARFCN Range (`first..last`, `step`) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `tactical_uhf_l_band` | `501` | `1350 - 1525 MHz` | TDD | `15 kHz` / Case A | `100 kHz` | `270000 .. 305000`, step `20` |
| `dod_s_band` | `502` | `2200 - 2400 MHz` | TDD | `30 kHz` / Case C | `100 kHz` | `440000 .. 480000`, step `20` |
| `dod_c_band` | `503` | `3100 - 3450 MHz` | TDD | `30 kHz` / Case C | `30 kHz` | `606668 .. 630000`, step `2` |
| `nato_band_iv` | `504` | `4400 - 5000 MHz` | TDD | `30 kHz` / Case C | `30 kHz` | `693334 .. 733332`, step `2` |

Key helpers:
- `get_tactical_band_preset(std::string_view)` / `get_tactical_band_preset(nr_band)`
- `get_all_tactical_band_presets()`
- `register_tactical_band_presets(span<const std::string_view>)` / `register_all_tactical_band_presets()`
- `freq_hz_to_tactical_arfcn(nr_band, double center_freq_hz)`: snaps a center frequency inside the preset range to the nearest valid channel-raster DL NR-ARFCN (per TS 38.104 Section 5.4.2.1).
- `validate_tactical_frequency_assignment(nr_band, double center_freq_hz, unsigned bw_mhz)`: validates channel bandwidth compatibility with the preset's SCS (per TS 38.104 Table 5.3.2-1) and verifies both carrier edges `[f_c - BW/2, f_c + BW/2]` remain inside the band boundaries.

In DU-high configuration (`du_high_unit_config::tactical_band_presets`), operators list preset names directly in YAML/CLI. During `autoderive_du_high_parameters_after_parsing(...)`, explicit `custom_freq_bands` entries take priority over presets sharing the same band number, and the combined set is registered with `band_helper::register_custom_bands(...)`. `validate_du_high_config(...)` rejects unknown preset names and combined counts exceeding `band_helper::max_nof_custom_bands` (`8`).

### 1.2 Hardened Defense OAM Remote Control (`DEF-OAM-001`)

`apps/services/remote_control/` extends `remote_control_appconfig`, its CLI11 schema, `remote_command_dispatcher`, and `remote_server`:

- **Backward-Compatible Default**: `security.auth_enabled` defaults to `false`, preserving all legacy unauthenticated remote control behavior and unit tests.
- **Authentication (MbedTLS 2.28.8)**:
  - **Bearer token**: constant-time comparison (`constant_time_string_equals`) of request `"auth_token"` against configured credentials.
  - **HMAC-SHA256 request signing**: verifies hex `"hmac"` computed via `mbedtls_md_hmac(MBEDTLS_MD_SHA256)` over `"<cmd>:<timestamp_ms>"` within `security.max_timestamp_skew` (default `30000ms`), zeroizing intermediate digests via `mbedtls_platform_zeroize`.
  - **Fail-closed credential check**: if `auth_enabled = true` and no credentials are configured, every request is denied.
- **RBAC Role Tiers (`remote_control_role`)**:
  - `viewer`: read-only commands (`version`, `help`, `defense_health`, `metrics_subscribe`, `metrics_unsubscribe`, `status`, `metrics`).
  - `operator`: operational RAN commands (`cell`, `cell_*`, `emcon`, `emcon_*`, `antijam`, `antijam_*`, `uac`, `uac_*`, `pnt`, `pnt_*`, `tx_gain`, `rx_gain`, `carrier_*`, `spectrum_*`).
  - `admin`: destructive and security-critical commands (`quit`, `emergency_zeroize`, `zeroize`, `zeroize_*`, `security_*`).
  - Explicit per-command overrides (`security.command_roles` / `set_command_role`) take precedence. Unmapped commands are denied fail-closed when `fail_closed_unmapped = true` (default).
- **Sliding-Window Rate Limiter**: rejects bursts exceeding `max_commands_per_second` within a 1-second sliding window (`0` = unlimited).
- **SIEM / TAK-Bridge Audit Logging**: emits one compact JSON record per handled request via a pluggable `remote_audit_sink` and/or `ocudulog` (`OAM` logger), recursively redacting any key containing `token`, `hmac`, `secret`, `password`, `apikey`, or `api_key` to `"[REDACTED]"`.

### 1.3 Defense Health Watchdog & Self-Healing Alarms (`DEF-OAM-002`)

`apps/services/watchdog/` adds `ocudu_defense_watchdog_app_service` (linked into `ocudu_app_services`):

- **`defense_watchdog`**:
  - Monitors three probe classes with strong `std::chrono` thresholds:
    1. **Late TX deadlines** (`late_tx_window`, `degraded_late_tx_deadlines_per_period`, `max_late_tx_deadlines_per_period`).
    2. **Task executor heartbeat stalls** (`degraded_executor_stall`, `max_executor_stall`).
    3. **RAN interface links** (`n2_amf`, `e1_cu_up`, `f1_du`, `ofh_ru` with statuses `unmonitored`, `up`, `degraded`, `down`).
  - Maintains per-component and aggregate health state (`healthy`, `degraded`, `critical`) with configurable `escalation_hysteresis_count` and `recovery_hysteresis_count` to prevent alarm flapping.
  - Emits structured SIEM/TAK JSON alarms via a pluggable `watchdog_alarm_sink` and the `WATCHDOG` `ocudulog` channel.
  - Invokes registered auto-recovery callbacks (`register_recovery_hook`) once per transition into `critical` state (supporting component-specific or `"*"` wildcard hooks).
  - Formats and optionally transmits POSIX `AF_UNIX` `SOCK_DGRAM` payloads to systemd `NOTIFY_SOCKET` (`WATCHDOG=1\nSTATUS=...` while healthy/degraded; `STATUS=...` without `WATCHDOG=1` when `critical`).
- **`defense_health_remote_command`**:
  - Implements `remote_command` (`cmd = "defense_health"`, authorized at the `viewer` RBAC tier).
  - Returns live aggregate state, uptime, per-component probe status, active alarms, counters, and formatted systemd status. Supports `"refresh": true` to trigger an on-demand `evaluate()`.

---

## 2. Configuration & Operator Usage Examples

### 2.1 DU YAML Configuration (Tactical Spectrum Presets)

```yaml
# Activate NATO Band IV (band 504) and DoD S-band (band 502) in one line.
tactical_band_presets:
  - nato_band_iv
  - dod_s_band

cell_cfg:
  band: 504
  dl_arfcn: 707000         # 4605.00 MHz in NATO Band IV (4400-5000 MHz TDD)
  channel_bandwidth_MHz: 20
  common_scs: 30
```

CLI equivalent:

```bash
odu -c du.yml --tactical_band_presets nato_band_iv dod_s_band
```

### 2.2 Hardened Defense Remote Control YAML / CLI

```yaml
remote_control:
  enabled: true
  bind_addr: 127.0.0.1
  port: 8001
  auth_enabled: true
  default_role: admin
  max_timestamp_skew_ms: 30000
  max_commands_per_second: 20
  fail_closed_unmapped: true
  audit_log_enabled: true
  role_tokens:
    - "tak-monitor:viewer:REPLACE_WITH_VIEWER_TOKEN"
  role_hmac_secrets:
    - "ew-ops:operator:REPLACE_WITH_OPERATOR_HMAC_SECRET"
    - "sec-admin:admin:REPLACE_WITH_ADMIN_HMAC_SECRET"
  command_roles:
    - "custom_diag:viewer"
```

### 2.3 Signed Remote Control Request Examples

**Bearer token (`viewer` querying `defense_health`):**

```json
{
  "cmd": "defense_health",
  "auth_token": "REPLACE_WITH_VIEWER_TOKEN",
  "refresh": true
}
```

**HMAC-SHA256 (`operator` invoking `emcon_set`):**

Compute `hmac = HMAC_SHA256(secret, "emcon_set:1735531200000")` as lowercase hex:

```json
{
  "cmd": "emcon_set",
  "actor": "ew-ops",
  "timestamp_ms": 1735531200000,
  "hmac": "<64-char-hex-hmac-sha256>"
}
```

**Example `defense_health` response payload:**

```json
{
  "cmd": "defense_health",
  "timestamp": 1735531200.123,
  "result": {
    "node_id": "tactical-du-01",
    "state": "healthy",
    "uptime_ms": 84210,
    "components": {
      "late_tx": { "state": "healthy", "in_window": 0, "total": 2 },
      "executors": { "main": { "state": "healthy", "stall_ms": 4 } },
      "links": {
        "n2_amf": { "status": "up", "state": "healthy", "detail": "" },
        "e1_cu_up": { "status": "up", "state": "healthy", "detail": "" },
        "f1_du": { "status": "up", "state": "healthy", "detail": "" },
        "ofh_ru": { "status": "up", "state": "healthy", "detail": "" }
      }
    },
    "active_alarms": [],
    "counters": {
      "evaluations": 84,
      "alarms_raised": 0,
      "recovery_invocations": 0,
      "late_tx_total": 2
    },
    "systemd_notify_status": "WATCHDOG=1\nSTATUS=tactical-du-01 state=healthy active_alarms=0 late_tx=0"
  }
}
```

---

## 3. SIEM / TAK-Bridge JSON Schemas

### 3.1 OAM Audit Event (`oam_audit`)

```json
{
  "event": "oam_audit",
  "ts_ms": 1735531200555,
  "actor": "ew-ops",
  "role": "operator",
  "cmd": "emcon_set",
  "outcome": "allowed",
  "reason": "ok",
  "request": {
    "cmd": "emcon_set",
    "auth_token": "[REDACTED]",
    "level": "silent"
  }
}
```

- `outcome`: `"allowed"` | `"denied"` | `"error"`.
- Sensitive keys (`*token*`, `*hmac*`, `*secret*`, `*password*`, `*api_key*`) are recursively replaced with `"[REDACTED]"`.

### 3.2 Watchdog Alarm Event (`watchdog_alarm`)

```json
{
  "event": "watchdog_alarm",
  "ts_ms": 1735531200000,
  "node_id": "tactical-du-01",
  "severity": "critical",
  "component": "f1_du",
  "state": "active",
  "detail": "SCTP association lost"
}
```

- `severity`: `"warning"` (degraded) | `"critical"` (critical) | `"info"` (cleared).
- `state`: `"active"` | `"cleared"`.

---

## 4. Requirements Traceability Table

| Requirement ID | Implementation Files | Test Target & Cases | Verification Result |
| :--- | :--- | :--- | :--- |
| `DEF-SPEC-001` | `include/ocudu/ran/tactical_bands.h`, `lib/ran/tactical_bands.cpp`, `lib/ran/CMakeLists.txt`, `apps/units/flexible_o_du/o_du_high/du_high/du_high_config.h`, `du_high_config_cli11_schema.cpp`, `du_high_config_validator.cpp`, `du_high_config_yaml_writer.cpp` | `tactical_bands_test` (8 tests: preset lookups, `band_helper` registration, ARFCN<->freq roundtrips for NATO Band IV 4600/4605 MHz, DoD S-band 2300 MHz, DoD C-band 3300 MHz, UHF/L-band 1450 MHz, selective registration, out-of-band/edge/BW rejection); `band_helper_test` (49 tests); `du_high_config_validator_test` (25 tests incl. `du_high_tactical_bands_config_test.*`) | **PASS** (8/8 + 49/49 + 25/25) |
| `DEF-OAM-001` | `apps/services/remote_control/remote_control_appconfig.h`, `remote_control_appconfig_cli11_schema.cpp`, `remote_command_dispatcher.{h,cpp}`, `remote_server.cpp`, `CMakeLists.txt` | `defense_remote_control_test` (8 tests: legacy auth-off compatibility, fail-closed empty creds, constant-time bearer auth, MbedTLS HMAC-SHA256 & replay window, viewer/operator/admin RBAC & fail-closed unmapped policy, sliding-window rate limiter, SIEM/TAK JSON audit redaction, CLI11 schema parsing); `remote_command_dispatcher_test` (8 tests) | **PASS** (8/8 + 8/8) |
| `DEF-OAM-002` | `apps/services/watchdog/defense_watchdog.{h,cpp}`, `defense_health_remote_command.{h,cpp}`, `apps/services/watchdog/CMakeLists.txt`, `apps/services/CMakeLists.txt` | `defense_watchdog_test` (5 tests: late-TX deadline transitions & hysteresis recovery, `n2_amf`/`e1_cu_up`/`f1_du`/`ofh_ru` link transitions & auto-recovery hook invocation, executor stall detection & recovery, systemd `NOTIFY_SOCKET` formatting & real `AF_UNIX` datagram delivery, `defense_health` remote command integrated with RBAC `viewer` dispatcher) | **PASS** (5/5) |


---

## Enabling & Disabling via YAML Configuration

All Workstream 6 Tactical Spectrum, Hardened OAM & Watchdog features default to disabled / omitted (see [YAML_FEATURE_TOGGLES.md](../mobile-ops/YAML_FEATURE_TOGGLES.md)):

| Req ID | Config File | Enable in YAML | Disable in YAML |
| :--- | :--- | :--- | :--- |
| `DEF-SPEC-001` | `du.yml` / `gnb.yml` | `tactical_band_presets: [nato_band_iv, dod_s_band]` | Omit `tactical_band_presets` or set `[]` |
| `DEF-OAM-001` | `cu_cp.yml` / `du.yml` / `gnb.yml` | `remote_control.enabled: true`, `auth_enabled: true`, `audit_log_enabled: true` | `auth_enabled: false`, `audit_log_enabled: false` (or `remote_control.enabled: false`) |
| `DEF-OAM-002` | `cu_cp.yml` / `du.yml` / `gnb.yml` | `watchdog.enabled: true` | `watchdog.enabled: false` |
