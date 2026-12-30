# EW Resilience: Instant EMCON, LPI/LPD Broadcast Control, and Stealth TX Power Control

## 1. Overview and Architecture

This module implements Electronic Warfare (EW) resilience controls across the OCUDU 5G NR Distributed Unit (DU), Radio Unit (RU), and Lower PHY to reduce electromagnetic detectability and allow instantaneous transition to zero-emission Radio Frequency (RF) silence without tearing down attached UE sessions.

### Component Architecture

```text
  Tactical C2 / WebSocket Remote Control (JSON)
     |
     +--> emcon_set / emcon_status / lpi_set / stealth_power_set
     |      (apps/units/flexible_o_du/o_du_high/du_high/commands/defense_emcon_remote_commands.{h,cpp})
     v
  defense_emcon_handler (include/ocudu/du/du_high/defense_emcon_config.h)
     |
     v
  emcon_controller (lib/scheduler/defense/emcon_controller.{h,cpp})
     |  Lock-free atomics: mode, transition timestamps, holdover window,
     |  suppressed slot/SSB/SIB1 counters, LPI overrides, stealth power config
     |
     +---> Radio Unit / Lower PHY (DEF-EW-001, DEF-EW-003)
     |       - ru_emcon_controller -> ru_emcon_controller_sdr_impl -> lower_phy_sector
     |       - lower_phy_baseband_processor::dl_process():
     |           * zeros TX IQ samples across all antenna ports
     |           * sets metadata.is_empty = true
     |           * drives rf_frontend_blanking_controller to rf_duplex_mode::rx_active
     |           * keeps ul_process() and downlink TTI cadence uninterrupted
     |       - ru_gain_controller -> coordinated DL TX gain attenuation (nominal_gain - backoff)
     |
     +---> MAC / Scheduler (DEF-EW-001, DEF-EW-002, DEF-EW-003)
             - cell_scheduler: flushes pre-scheduled DL lookahead on silence entry,
               gates DL scheduling, preserves UE contexts and HARQ state during holdover
             - rlf_detector: pauses RLF KO accumulation while EMCON holdover is active
             - ssb_scheduler: runtime LPI SSB periodicity override + 64-bit beam bitmask
             - sib1_scheduler: runtime LPI SIB1 retx periodicity override + on-demand SIB1 gating
             - pusch_power_controller & pucch_power_controller:
                 runtime UL SINR target backoff + closed-loop f_cl/g_cl power cap
```

### EMCON Operating Postures

| Posture | RF TX Mute | RF Front-End Mode | DL Scheduling | UE Contexts |
| :--- | :--- | :--- | :--- | :--- |
| `active` | Off | Normal TDD/FDD (`tx_active` on DL slots) | Normal (respects any LPI/stealth overrides) | Active |
| `tx_minimal_beacon` | Off | Normal on beacon slots, `rx_active` on empty slots | Reduced-duty-cycle SSB and LPI/on-demand SIB1 | Active |
| `rx_only_silent` | On (all-zero IQ) | Forced `rx_active` (zero RF emissions) | All DL grants suppressed; passive UL sensing retained | Preserved during holdover window |

## 2. Configuration and Operator Usage

### Enabling Remote Control in DU YAML Configuration

Enable the OCUDU remote control WebSocket server in `cu_cp.yml` / `du.yml` (e.g., `configs/ocudu/du_zmq_broker.yml`):

```yaml
remote_control:
  enabled: true
  bind_addr: 127.0.0.1
  port: 8001
```

Once `odu` starts, the following four JSON remote commands are automatically registered on the DU remote control interface:
- `emcon_set`
- `emcon_status`
- `lpi_set`
- `stealth_power_set`

### JSON Remote Command Reference

#### 1. Instant EMCON Silence and Resume (`emcon_set`)

Engage zero-emission RF silence with a 30-second UE context holdover window:

```json
{
  "cmd": "emcon_set",
  "mode": "rx_only_silent",
  "holdover_ms": 30000
}
```

Switch to minimal-beacon posture:

```json
{
  "cmd": "emcon_set",
  "mode": "tx_minimal_beacon"
}
```

Resume normal active transmission and scheduling:

```json
{
  "cmd": "emcon_set",
  "mode": "active"
}
```

Validation rules:
- `mode` (mandatory string): `"active"`, `"tx_minimal_beacon"`, or `"rx_only_silent"`.
- `holdover_ms` (optional integer): `[0, 3600000]` ms (`[Implementation-defined]`, default `30000` ms).

#### 2. Live Telemetry Query (`emcon_status`)

```json
{
  "cmd": "emcon_status"
}
```

Example JSON response:

```json
{
  "mode": "rx_only_silent",
  "tx_muted": true,
  "suppressed_slots": 240,
  "suppressed_ssbs": 12,
  "suppressed_sib1s": 6,
  "mode_transitions": 1,
  "holdover_ms": 30000,
  "holdover_elapsed_ms": 5000,
  "holdover_active": true,
  "holdover_expired": false,
  "lpi_ssb_period_ms": 160,
  "lpi_ssb_beam_mask": 1,
  "lpi_sib1_period_ms": 160,
  "on_demand_sib1_only": true,
  "dl_tx_backoff_db": 12.0,
  "ul_sinr_backoff_db": 6.0,
  "ul_power_cap_db": 0.0
}
```

#### 3. LPI/LPD Broadcast Control (`lpi_set`)

Reduce SSB cadence from 20 ms to 160 ms, restrict transmission to beam 0 only (`mask = 0x1`), slow SIB1 retransmission to 160 ms, and gate periodic SIB1 to on-demand only:

```json
{
  "cmd": "lpi_set",
  "ssb_period_ms": 160,
  "ssb_beam_mask": 1,
  "sib1_period_ms": 160,
  "on_demand_sib1_only": true
}
```

Revert SSB and SIB1 periods to cell defaults (using `null`) and restore all beams:

```json
{
  "cmd": "lpi_set",
  "ssb_period_ms": null,
  "ssb_beam_mask": 18446744073709551615,
  "sib1_period_ms": null,
  "on_demand_sib1_only": false
}
```

Validation rules:
- At least one field must be present.
- `ssb_period_ms`: `null` or valid 3GPP TS 38.331 `ssb-periodicityServingCell` value in `{5, 10, 20, 40, 80, 160}`.
- `ssb_beam_mask`: unsigned 64-bit bitmask (bit `i` enables SSB index `i`).
- `sib1_period_ms`: `null` or supported LPI cadence in `{20, 40, 80, 160, 320, 640}`.
- `on_demand_sib1_only`: boolean.

#### 4. Stealth TX Power Control (`stealth_power_set`)

Apply 12 dB DL RU TX gain backoff, 6 dB UL closed-loop SINR target backoff (PUSCH and PUCCH), and a 0 dB upper cap on UE closed-loop power adjustment (`f_cl` / `g_cl`):

```json
{
  "cmd": "stealth_power_set",
  "tx_backoff_db": 12.0,
  "ul_sinr_backoff_db": 6.0,
  "ul_power_cap_db": 0.0
}
```

Clear the UL power cap and restore nominal TX power:

```json
{
  "cmd": "stealth_power_set",
  "tx_backoff_db": 0.0,
  "ul_sinr_backoff_db": 0.0,
  "ul_power_cap_db": null
}
```

Validation rules:
- At least one field must be present.
- `tx_backoff_db`: finite number in `[0.0, 60.0]` dB (`[Implementation-defined]`).
- `ul_sinr_backoff_db`: finite number in `[0.0, 30.0]` dB (`[Implementation-defined]`).
- `ul_power_cap_db`: `null` or finite number in `[-30.0, 24.0]` dB (`[Implementation-defined]`).

## 3. Requirements Traceability Table

| Requirement ID | Description | Source Files | Unit Test Cases (`defense_emcon_lpi_test`) | Verification Result |
| :--- | :--- | :--- | :--- | :--- |
| `DEF-EW-001` | Instant EMCON zero-emission RF silence and resume with active UE session preservation and holdover | `include/ocudu/du/du_high/defense_emcon_config.h`, `lib/scheduler/defense/emcon_controller.{h,cpp}`, `include/ocudu/phy/lower/lower_phy_controller.h`, `lib/phy/lower/lower_phy_impl.h`, `lib/phy/lower/lower_phy_baseband_processor.{h,cpp}`, `include/ocudu/ru/ru_controller.h`, `lib/ru/sdr/ru_controller_sdr_impl.{h,cpp}`, `lib/scheduler/cell_scheduler.{h,cpp}`, `lib/mac/mac_sched/rlf_detector.h` | `DefEw001_EmconControllerTransitionsAndHoldover`, `DefEw001_LowerPhyBasebandProcessorZeroEmissionTxMute`, `DefEw001_RuEmconControllerForwardsToAllSectors`, `DefEw001_SchedulerSilenceAndResumePreservesUeContexts` | PASS (4/4) |
| `DEF-EW-002` | LPI/LPD reduced-duty-cycle SSB periodicity override, 64-bit tactical beam masking, SIB1 periodicity override, and on-demand SIB1 gating | `lib/scheduler/common_scheduling/ssb_scheduler.{h,cpp}`, `lib/scheduler/common_scheduling/sib1_scheduler.{h,cpp}`, `lib/scheduler/common_scheduling/si_scheduler.{h,cpp}` | `DefEw002_LpiSsbDutyCycleReductionAndBeamMask`, `DefEw002_LpiSib1PeriodOverrideAndOnDemandGating` | PASS (2/2) |
| `DEF-EW-003` | Stealth TX power control: PUSCH/PUCCH closed-loop UL SINR target backoff, `f_cl`/`g_cl` cap, cell-wide UE propagation, and coordinated RU DL TX gain backoff | `lib/scheduler/support/pusch_power_controller.{h,cpp}`, `lib/scheduler/support/pucch_power_controller.{h,cpp}`, `lib/scheduler/ue_context/ue_cell_repository.{h,cpp}`, `lib/scheduler/defense/emcon_controller.{h,cpp}` | `DefEw003_PuschStealthPowerBackoffAndCap`, `DefEw003_PucchStealthPowerBackoffAndCap`, `DefEw003_RuGainControllerCoordinatedDlStealthBackoff` | PASS (3/3) |
| `DEF-EW-004` | Runtime JSON remote commands (`emcon_set`, `emcon_status`, `lpi_set`, `stealth_power_set`) and DU/RU wiring | `apps/units/flexible_o_du/o_du_high/du_high/commands/defense_emcon_remote_commands.{h,cpp}`, `apps/units/flexible_o_du/o_du_high/o_du_high_unit_factory.cpp`, `apps/units/flexible_o_du/split_helpers/flexible_o_du_factory.cpp`, `apps/units/flexible_o_du/split_helpers/flexible_o_du_impl.cpp` | `DefEw004_RemoteCommandsValidTransitionsAndTelemetry`, `DefEw004_RemoteCommandsRejectMalformedInputs` | PASS (2/2) |

### Regression Verification Summary

| Target | Result |
| :--- | :--- |
| `defense_emcon_lpi_test` | 11 / 11 PASSED |
| `lower_phy_test` | 482 / 482 PASSED |
| `common_scheduler_test` | 1137 / 1137 PASSED |
| `sched_ue_context_test` | 182 / 182 PASSED |
| `du_high_remote_commands_test` | 56 / 56 PASSED |
| `odu` binary | Compiled and linked cleanly (0 warnings, 0 errors) |


---

## Enabling & Disabling via YAML Configuration

All Workstream 2 EW/EMCON/LPI features default to `false` for baseline 5G compatibility and are toggled under `defense:` in `du.yml` / `gnb.yml` (see [YAML_FEATURE_TOGGLES.md](../mobile-ops/YAML_FEATURE_TOGGLES.md)):

```yaml
defense:
  emcon_enabled: true          # DEF-EW-001 / DEF-EW-004 (set false to disable emcon_set/emcon_status)
  lpi_enabled: true            # DEF-EW-002 / DEF-EW-004 (set false to disable lpi_set)
  stealth_power_enabled: true  # DEF-EW-003 / DEF-EW-004 (set false to disable stealth_power_set)
```
